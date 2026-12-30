"""Exercise AArch64 i128 and integer-class aggregate C variadic ABI locations."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                UC_ARM64_REG_X0)

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
CALLER, CALLEE, END, STACK = (mixed[k] for k in ("CALLER", "CALLEE", "END", "STACK"))
LO, HI, TAIL = (mixed[k] for k in ("FIRST", "SECOND", "LAST"))


def fixture(windows):
    src = [h["PRELUDE"], """
#[repr(C)] pub struct Tiny { a:u8,b:u8,c:u8 }
#[repr(C)] pub struct Odd { a:u64,b:u32 }
#[repr(C)] pub struct Pair { a:u64,b:u64 }
#[repr(C,align(16))] pub struct Aligned { a:u64,b:u64 }
#[repr(C)] pub struct Big { a:u64,b:u64,c:u64 }
"""]
    cases = []
    for ty, count, fixed in product(("u128", "Pair", "Aligned", "Big", "Tiny", "Odd"), range(1, 12), (False, True)):
        key = f"{ty}_{count}_{int(fixed)}"
        params = ["u64"] * (count if fixed else 1) + ([ty] if fixed else [])
        sig = ",".join(params)
        val = {"u128":"v", "Tiny":"Tiny{a:1,b:2,c:3}", "Odd":"Odd{a:lo,b:hi as u32}", "Big":"Big{a:lo,b:hi,c:lo}"}.get(ty, f"{ty}{{a:lo,b:hi}}")
        args = ",".join(["lo"] * count + [val, "tail"])
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "C" fn({sig}, ...)->u64, lo:u64, hi:u64, v:u128, tail:u64
) -> u64 {{unsafe {{ sink({args}) }} }}
""")
        if not windows and (fixed or ty == "u128"):
            named = ",".join(f"a{i}:{t}" for i,t in enumerate(params))
            skip = "" if fixed else "let _:u64 = unsafe{va_arg(&mut ap)};" * (count - 1)
            read = f"a{count}" if fixed else "unsafe{va_arg::<u128>(&mut ap)}"
            field = read + ".b as u64" if ty != "u128" else f"({read}) as u64"
            advance = "" if fixed else f"let _:u128 = {read};"
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{key}_word({named}, mut ap:...)->u64 {{
    {skip} {field}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{key}_tail({named}, mut ap:...)->u64 {{
    {skip} {advance} unsafe{{va_arg(&mut ap)}}
}}
""")
        cases.append((key, ty, count, fixed))
    return "\n".join(src).encode(), cases


def execute(code, apple, receiver=None):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(CALLER, STACK - CALLER)
    cpu.mem_write(CALLER, bytes(code))
    if receiver:
        cpu.mem_write(CALLEE, bytes(receiver))
    cpu.reg_write(UC_ARM64_REG_SP, STACK)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    for i, value in enumerate([CALLEE, LO, HI] + ([] if apple else [0]) + [LO, HI, TAIL]):
        cpu.reg_write(UC_ARM64_REG_X0 + i, value)
    stop = END if receiver else CALLEE
    cpu.emu_start(CALLER, stop, count=1024)
    if cpu.reg_read(UC_ARM64_REG_PC) != stop:
        raise AssertionError("missing call or return")
    if receiver:
        if cpu.reg_read(UC_ARM64_REG_SP) != STACK:
            raise AssertionError("unbalanced stack")
        return cpu.reg_read(UC_ARM64_REG_X0)
    return cpu


def check_calls(stock, rustle, target, key, ty, count, fixed):
    apple = "apple" in target
    width = 1 if ty in ("Big", "Tiny") else 2
    aligned = ty == "u128" or (("windows" in target or apple) and ty == "Aligned")
    gp = min(count, 8) if fixed or not apple else 1
    slots = list(range(gp)) + [8+i for i in range(count - gp)]
    cursor = (8 if not fixed and apple else gp) + count - gp
    if aligned and (not apple or cursor >= 8):
        cursor += cursor % 2
    if width == 2 and cursor == 7:
        cursor = 8
    if aligned and cursor >= 8:
        cursor += cursor % 2
    slots.extend(range(cursor, cursor + width))
    tail = max(8, cursor + width) if apple else cursor + width
    slots.append(tail)
    for code in (stock, rustle):
        cpu = execute(code["send_" + key], apple)
        sp = cpu.reg_read(UC_ARM64_REG_SP)
        def read(i):
            if i < 8:
                return cpu.reg_read(UC_ARM64_REG_X0+i)
            return int.from_bytes(cpu.mem_read(sp + 8*(i-8), 8), "little")
        actual = [read(i) for i in slots]
        if ty == "Big":
            start = actual[-2]
            actual[-2:-1] = [int.from_bytes(cpu.mem_read(start+j, 8), "little") for j in (0,8,16)]
        expected = [LO]*count + [LO, HI] + ([LO] if ty == "Big" else []) + [TAIL]
        if ty == "Tiny":
            actual[count] &= 0xffffff
            expected[count:-1] = [0x030201]
        elif ty == "Odd":
            actual[count+1] &= 0xffffffff
            expected[count+1] &= 0xffffffff
        if actual != expected:
            raise AssertionError((target, key, code is stock, slots, actual, expected))


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    for target in mixed["TARGETS"]:
        windows = "windows" in target
        apple = "apple" in target
        source, cases = fixture(windows)
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
        n = 0
        for key, ty, count, fixed in cases:
            check_calls(stock, rustle, target, key, ty, count, fixed)
            if windows or (not fixed and ty != "u128"):
                continue
            for field, expected in (("word", {"u128":LO,"Tiny":2,"Odd":HI & 0xffffffff}.get(ty, HI)), ("tail", TAIL)):
                for sender, receiver in ((stock, stock), (stock, rustle), (rustle, stock)):
                    actual = execute(sender["send_" + key], apple, receiver[f"read_{key}_{field}"])
                    if actual != expected:
                        raise AssertionError((target, key, field, sender is stock, receiver is stock, actual, expected))
                    n += 1
        print(f"{target} passed {len(cases)} call layouts and {n} round trips")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
