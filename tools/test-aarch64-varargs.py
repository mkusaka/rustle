"""Compare AArch64 scalar C variadic call locations with the stock compiler."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                UC_ARM64_REG_X0, UC_ARM64_REG_Q0)

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
CALLER, END, STACK = (mixed[k] for k in ("CALLER", "END", "STACK"))
VALUE = 0x8822776655443322
BITS = 0xfff8000023456789


def fixture():
    src = [mixed["SOURCE"].decode()]
    cases = []
    for fixed, ty in product((1, 2, 5, 8, 9, 11), ("i32", "f64", "mixed")):
        types = (["i32", "f64", "u64", "i32", "f64"] * 5 if ty == "mixed" else [ty] * 22)
        names = {"i32": "s", "u64": "n", "f64": "d"}
        key = f"send_{ty}_{fixed}"
        args = ",".join(names[t] for t in types)
        sig = ",".join(types[:fixed])
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {key}(
    sink:unsafe extern "C" fn({sig}, ...)->u64, n:u64, s:i32, d:f64
) -> u64 {{unsafe {{ sink({args}) }} }}
""")
        cases.append((key, types, fixed))
    return "\n".join(src).encode(), cases


def snapshot(body, target, types, fixed):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(CALLER, STACK - CALLER)
    cpu.mem_write(CALLER, bytes(body))
    cpu.reg_write(UC_ARM64_REG_SP, STACK)
    cpu.reg_write(UC_ARM64_REG_LR, END + 16)
    cpu.reg_write(UC_ARM64_REG_X0, END)
    cpu.reg_write(UC_ARM64_REG_X0 + 1, VALUE)
    cpu.reg_write(UC_ARM64_REG_X0 + 2, 0xabcd8765)
    cpu.reg_write(UC_ARM64_REG_Q0, BITS)
    cpu.emu_start(CALLER, END, count=512)
    if cpu.reg_read(UC_ARM64_REG_PC) != END:
        raise AssertionError("did not reach the variadic callee")
    stack = cpu.reg_read(UC_ARM64_REG_SP)
    gp = fp = 0
    result = []
    for i, ty in enumerate(types):
        width = 4 if ty == "i32" else 8
        apple = "apple" in target
        unnamed = i >= fixed
        vector = ty == "f64" and "windows" not in target
        if (apple and unnamed) or (fp if vector else gp) >= 8:
            slot = width if apple and not unnamed else 8
            stack = (stack + slot - 1) // slot * slot
            bits = int.from_bytes(cpu.mem_read(stack, width), "little")
            stack += slot
        elif vector:
            bits = cpu.reg_read(UC_ARM64_REG_Q0 + fp)
            fp += 1
        else:
            bits = cpu.reg_read(UC_ARM64_REG_X0 + gp)
            gp += 1
        result.append(bits & ((1 << (width * 8)) - 1))
    return result


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target in mixed["TARGETS"]:
        for mode in ("llvm", plugin):
            code = mixed["compile_code"](compiler, objdump, target, mode, source)
            for key, types, fixed in cases:
                actual = snapshot(code[key], target, types, fixed)
                expected = [{"i32": 0xabcd8765, "u64": VALUE, "f64": BITS}[ty] for ty in types]
                if actual != expected:
                    raise AssertionError(f"{target} {key} invalid arg {next(i for i in range(len(types)) if actual[i]!=expected[i])}")
        print(f"{target} passed {len(cases)} variadic calls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
