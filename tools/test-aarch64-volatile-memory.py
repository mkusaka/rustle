"""Trace volatile memory intrinsics on freestanding AArch64 objects."""
import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X8)

platform = runpy.run_path(str(Path(__file__).with_name("test-aarch64-volatile-platforms.py")))
fpcr = platform["fpcr"]
DATA = 0x30000
ELF = ("aarch64-unknown-linux-gnu", "aarch64-unknown-fuchsia", "aarch64v8r-unknown-none",
       "aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat")
SIZES = {0: "Empty", 1: "u8", 3: "Triple", 4: "u32", 16: "u128"}


PAYLOADS = {17: ("u8", 1), 24: ("u64", 8), 64: ("u128", 16), 257: ("u8", 1)}


def aggregates():
    lines = ["""
#[rustc_intrinsic] unsafe fn volatile_load<T>(p:*const T)->T;
#[rustc_intrinsic] unsafe fn volatile_store<T>(p:*mut T, value:T);
#[rustc_intrinsic] unsafe fn unaligned_volatile_load<T>(p:*const T)->T;
#[rustc_intrinsic] unsafe fn unaligned_volatile_store<T>(p:*mut T, value:T);
"""]
    for size, (elem, align) in PAYLOADS.items():
        ty = f"Payload{size}"
        lines.append(f"""
#[repr(C)] pub struct {ty}([{elem}; {size // align}]);
impl Copy for *const {ty} {{}}
""")
        for prefix in ("", "unaligned_"):
            lines.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{prefix}large{size}(p:*const {ty})->{ty} {{
    unsafe {{ {prefix}volatile_load(p); {prefix}volatile_load(p) }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{prefix}large{size}(p:*mut {ty}, x:{ty}) {{
    unsafe {{ {prefix}volatile_store(p, x); }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{prefix}alias{size}(d:*mut {ty}, s:*const {ty}) {{
    unsafe {{ {prefix}volatile_store(d, {prefix}volatile_load(s)); }}
}}
""")
    return lines


def check_aggregates(cpu, addresses, accesses, initial):
    # These non-homogeneous payloads are passed indirectly in AAPCS64.
    # x1 points to the caller's value and x8 names return storage.
    tests = 0
    for size, (_, align) in PAYLOADS.items():
        for prefix in ("", "unaligned_"):
            for store in (False, True):
                name = ("send_" if store else "read_") + prefix + "large" + str(size)
                for skew in range(0, 16, 1 if prefix else align):
                    pos = 32 + skew
                    slot = 512
                    memory = bytearray((i * 17 + (i >> 8)) % 256 for i in range(1024))
                    cpu.context_restore(initial)
                    cpu.mem_write(DATA, bytes(memory))
                    cpu.reg_write(UC_ARM64_REG_X0, DATA + pos)
                    cpu.reg_write(UC_ARM64_REG_X1 if store else UC_ARM64_REG_X8, DATA + slot)
                    dst, src = (pos, slot) if store else (slot, pos)
                    memory[dst:dst + size] = memory[src:src + size]
                    accesses.clear()
                    cpu.emu_start(addresses[name], fpcr["END"], count=8192)
                    if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
                        raise AssertionError((name, "invalid return"))
                    if cpu.mem_read(DATA, 1024) != memory:
                        raise AssertionError((name, skew, "incorrect value or guard bytes"))
                    observed = [a for a in accesses if pos <= a[1] < pos + size]
                    expected = [(UC_MEM_WRITE if store else UC_MEM_READ, pos + i, 1) for i in range(size)]
                    if observed != expected * (1 if store else 2):
                        raise AssertionError((name, skew, len(observed), observed[:5]))
                    tests += 1
            name = f"send_{prefix}alias{size}"
            offset = 1 if prefix else align
            for dst, src in ((32, 32), (32, 32 + offset), (32 + offset, 32)):
                memory = bytearray((i * 17 + (i >> 8)) % 256 for i in range(1024))
                cpu.context_restore(initial)
                cpu.mem_write(DATA, bytes(memory))
                cpu.reg_write(UC_ARM64_REG_X0, DATA + dst)
                cpu.reg_write(UC_ARM64_REG_X1, DATA + src)
                memory[dst:dst + size] = memory[src:src + size]
                accesses.clear()
                cpu.emu_start(addresses[name], fpcr["END"], count=8192)
                if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
                    raise AssertionError((name, "invalid return"))
                expected = ([(UC_MEM_READ, src + i, 1) for i in range(size)]
                            + [(UC_MEM_WRITE, dst + i, 1) for i in range(size)])
                if cpu.mem_read(DATA, 1024) != memory or accesses != expected:
                    raise AssertionError((name, dst, src, len(accesses), accesses[:5]))
                tests += 1
    return tests


def fixture():
    lines = ["#![feature(intrinsics)]", fpcr["BASE"].decode(), """
#[rustc_intrinsic] unsafe fn volatile_copy_memory<T>(dst:*mut T, src:*const T, count:usize);
#[rustc_intrinsic] unsafe fn volatile_copy_nonoverlapping_memory<T>(dst:*mut T, src:*const T, count:usize);
#[rustc_intrinsic] unsafe fn volatile_set_memory<T>(dst:*mut T, val:u8, count:usize);
pub struct Empty;
#[repr(C)] pub struct Triple(u8,u8,u8);
impl Copy for usize {}
impl Copy for u8 {}
"""]
    for size, ty in SIZES.items():
        lines.append(f"impl Copy for *mut {ty} {{}} impl Copy for *const {ty} {{}}")
        for name, op in (("fill", "set"), ("copy", "copy_nonoverlapping"), ("move", "copy")):
            src = "u8" if name == "fill" else f"*const {ty}"
            lines.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{name}{size}(d:*mut {ty}, s:{src}, n:usize) {{
    unsafe {{
        volatile_{op}_memory(d, s, n);
        volatile_{op}_memory(d, s, n);
    }}
}}
""")
    lines.extend(aggregates())
    return "\n".join(lines).encode()


def exercise(cpu, addresses):
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr - DATA, size)),
                        begin=DATA, end=DATA + 1023)
    initial = cpu.context_save()
    tests = 0
    for size in SIZES:
        step = max(size, 1)
        for op in ("copy", "fill", "move"):
            name = f"send_{op}{size}"
            pairs = [(16, 512), (512, 16)]
            if op == "move":
                pairs += [(32, 32), (32, 32 + step), (32 + step, 32)]
            for dst, src in pairs:
                for n in (0, 1, 2, 3, 7, 13, 23):
                    count = n * size
                    memory = bytearray((i * 17 + (i >> 8)) % 256 for i in range(1024))
                    cpu.context_restore(initial)
                    cpu.mem_write(DATA, bytes(memory))
                    cpu.reg_write(UC_ARM64_REG_X0, DATA + dst)
                    cpu.reg_write(UC_ARM64_REG_X1, 0xad if op == "fill" else DATA + src)
                    cpu.reg_write(UC_ARM64_REG_X2, n)
                    expected = []
                    for _ in range(2):
                        data = bytes([0xad]) * count if op == "fill" else memory[src:src + count]
                        memory[dst:dst + count] = data
                        reverse = op == "move" and src < dst < src + count
                        for i in reversed(range(count)) if reverse else range(count):
                            if op != "fill":
                                expected.append((UC_MEM_READ, src + i, 1))
                            expected.append((UC_MEM_WRITE, dst + i, 1))
                    accesses.clear()
                    cpu.emu_start(addresses[name], fpcr["END"], count=8192)
                    if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
                        raise AssertionError((name, "invalid return"))
                    if cpu.mem_read(DATA, 1024) != memory or accesses != expected:
                        raise AssertionError((name, dst, src, n, len(accesses), accesses[:5], expected[:5]))
                    tests += 1
    tests += check_aggregates(cpu, addresses, accesses, initial)
    cpu.hook_del(hook)
    return tests


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    for target in (*ELF, *platform["TARGETS"]):
        for level in (0, 3):
            if target in ELF:
                cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, fixture(), "send_fill1", ())
            else:
                with tempfile.TemporaryDirectory() as cwd:
                    subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", target,
                                    "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                                    "--emit=obj", "-o", "memory.o", "-"],
                                   cwd=cwd, input=fixture(), check=True)
                    cpu, addresses = platform["load"](Path(cwd, "memory.o").read_bytes(), "apple" in target)
            print(f"{target} O{level}: {exercise(cpu, addresses)} volatile memory cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
