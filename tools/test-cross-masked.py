"""Check unaligned masked SIMD transfers and disabled lanes on AArch64 and RV64."""
import argparse
from pathlib import Path
import runpy

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE
from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV64
from unicorn.riscv_const import (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_A2, UC_RISCV_REG_PC,
                                 UC_RISCV_REG_RA, UC_RISCV_REG_SP, UC_RISCV_REG_MSTATUS)
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                UC_ARM64_REG_X1, UC_ARM64_REG_X2)

fpcr = runpy.run_path(str(Path(__file__).with_name("test-aarch64-fpcr.py").resolve()))
rv = runpy.run_path(str(Path(__file__).with_name("test-riscv64-abi.py").resolve()))
DATA = 0xB0000
GUARD = DATA + 4096
VECTOR, MASK = 256, 512


def fixture():
    lines = ["""#![feature(core_intrinsics, repr_simd, f16, f128)]
#![no_std]
use core::intrinsics::simd::{SimdAlign, simd_masked_load, simd_masked_store};
"""]
    cases = {}
    for i, ty in enumerate(("u16", "u32", "u64", "u128", "f16", "f32", "f64", "f128")):
        width = int(ty[1:]) // 8
        lanes = 16 // width
        lines.append(f"""
#[repr(simd)] #[derive(Clone,Copy)] pub struct V{i}([{ty}; {lanes}]);
#[repr(simd)] #[derive(Clone,Copy)] pub struct M{i}([i8; {lanes}]);
""")
        for op in ("load", "store"):
            name = f"send_{op}_{ty}"
            assign = "*v = " if op == "load" else ""
            lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(v: *mut V{i}, p: *mut {ty}, m: *const M{i}) {{
    unsafe {{ {assign}simd_masked_{op}::<_, _, _, {{SimdAlign::Unaligned}}>(*m, p, *v); }}
}}
""")
            cases[name] = (op, width, lanes)
    return "\n".join(lines).encode(), cases


def exercise(cpu, addresses, cases, strict, regs, end, sp):
    r0, r1, r2, pc, stack = regs
    cpu.mem_unmap(GUARD, 4096)
    initial = cpu.context_save()
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr - DATA, size)),
                        begin=DATA, end=GUARD - 1)
    original = bytes((i * 23 + 0x81 + (i >> 8)) % 256 for i in range(4096))
    tests = 0
    for name, (op, width, lanes) in cases.items():
        action = UC_MEM_READ if op == "load" else UC_MEM_WRITE
        # Disabled lanes may point at an unmapped page. Reads and writes
        # can also overlap the vector or mask passed by value.
        aliases = (VECTOR - 1, VECTOR + 1, MASK - 1, MASK + 1)
        for start in (*range(32, 48), *aliases, 4096, 4096 - 1 - width):
            limit = min(lanes, (4096 - start) // width)
            patterns = {0, (1 << limit) - 1}
            if limit == lanes:
                patterns.update([1 << i for i in range(lanes)])
                patterns.update([0x55 & ((1 << lanes) - 1), 0xaa & ((1 << lanes) - 1)])
            for mask in sorted(patterns):
                enabled = [bool(mask & (1 << i)) for i in range(lanes)]
                data = bytearray(original)
                data[MASK:MASK+lanes] = bytes(255 * b for b in enabled)
                expected = data.copy()
                region = set()
                for lane, active in enumerate(enabled):
                    if active:
                        reg = VECTOR + lane * width
                        mem = start + lane * width
                        region.update(range(mem, mem + width))
                        dst, src = (reg, mem) if op == "load" else (mem, reg)
                        expected[dst:dst+width] = data[src:src+width]
                cpu.context_restore(initial)
                cpu.mem_write(DATA, bytes(data))
                cpu.reg_write(r0, DATA + VECTOR)
                cpu.reg_write(r1, DATA + start)
                cpu.reg_write(r2, DATA + MASK)
                accesses.clear()
                cpu.emu_start(addresses[name], end, count=4096)
                if cpu.reg_read(pc) != end or cpu.reg_read(stack) != sp:
                    raise AssertionError((name, start, mask, "invalid return"))
                if cpu.mem_read(DATA, 4096) != expected:
                    raise AssertionError((name, start, mask, "incorrect result"))
                touched = set()
                for access, offset, size in accesses:
                    if start in aliases:
                        # A memory hook cannot distinguish an argument
                        # fetch from the transfer when the ranges overlap.
                        continue
                    if VECTOR <= offset < VECTOR + 16 or MASK <= offset < MASK + lanes:
                        continue
                    if access != action or (strict and offset % size):
                        raise AssertionError((name, start, mask, access, offset, size))
                    touched.update(range(offset, offset + size))
                if start not in aliases and touched != region:
                    raise AssertionError((name, start, mask, "incorrect transfer region"))
                tests += 1
    cpu.hook_del(hook)
    return tests


def arm64(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    source, cases = fixture()
    for target, flag in (("aarch64-unknown-linux-gnu", "+strict-align"),
                         ("aarch64-unknown-linux-musl", "-strict-align")):
        for level in (0, 3):
            cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, source,
                                          next(iter(cases)), ["-Ctarget-feature=" + flag])
            regs = (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_PC, UC_ARM64_REG_SP)
            count = exercise(cpu, addresses, cases, flag.startswith("+"), regs, fpcr["END"], fpcr["SP"])
            print(f"{target} {flag} O{level}: {count} masked SIMD cases passed", flush=True)


def riscv64(compiler, plugin):
    source, cases = fixture()
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"):
        for level in ("0", "3"):
            code = rv["compile_code"](compiler, target, plugin, source, linked=True, opt=level)
            cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
            base, end, sp = rv["CALLEE"], rv["END"], rv["STACK"]
            cpu.mem_map(base, sp - base + 4096)
            cpu.mem_write(base, code[next(iter(cases))][0])
            cpu.reg_write(UC_RISCV_REG_MSTATUS, 3 << 13)
            cpu.reg_write(UC_RISCV_REG_RA, end)
            cpu.reg_write(UC_RISCV_REG_SP, sp)
            regs = (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_A2, UC_RISCV_REG_PC, UC_RISCV_REG_SP)
            addresses = {name: code[name][1] for name in cases}
            count = exercise(cpu, addresses, cases, True, regs, end, sp)
            print(f"{target} O{level}: {count} masked SIMD cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    parser.add_argument("--arch", choices=["arm64", "riscv64", "both"], default="both")
    args = parser.parse_args()
    compiler, plugin = str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True))
    if args.arch in ("arm64", "both"):
        arm64(compiler, plugin, args.linker)
    if args.arch in ("riscv64", "both"):
        riscv64(compiler, plugin)
