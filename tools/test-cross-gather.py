"""Check SIMD gather, scatter and disabled pointers on AArch64 and RV64."""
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


POINTERS = 768


def fixture():
    lines = ["""#![feature(core_intrinsics, repr_simd, f16, f128)]
#![no_std]
use core::intrinsics::simd::{simd_gather, simd_scatter};
"""]
    cases = {}
    shapes = (("u8", 4, 8), ("u16", 4, 16), ("u32", 4, 32), ("u64", 2, 64),
              ("u128", 2, 128), ("f16", 4, 8), ("f32", 4, 16), ("f64", 2, 32), ("f128", 2, 64))
    for i, (ty, lanes, bits) in enumerate(shapes):
        width = int(ty[1:]) // 8
        lines.append(f"""
#[repr(simd)] #[derive(Clone,Copy)] pub struct V{i}([{ty}; {lanes}]);
#[repr(simd)] #[derive(Clone,Copy)] pub struct M{i}([i{bits}; {lanes}]);
#[repr(simd)] #[derive(Clone,Copy)] pub struct P{i}([*mut {ty}; {lanes}]);
""")
        for op in ("gather", "scatter"):
            name = f"send_{op}_{ty}"
            assign = "*v = " if op == "gather" else ""
            lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(v: *mut V{i}, p: *const P{i}, m: *const M{i}) {{
    unsafe {{ {assign}simd_{op}(*v, *p, *m); }}
}}
""")
            cases[name] = (op, width, lanes, bits // 8)
    return "\n".join(lines).encode(), cases


def exercise(cpu, addresses, cases, strict, regs, end, sp):
    r0, r1, r2, pc, stack = regs
    cpu.mem_unmap(GUARD, 4096)
    initial = cpu.context_save()
    original = bytes((i * 23 + 0x81 + (i >> 8)) % 256 for i in range(4096))
    tests = 0
    for name, (op, width, lanes, mask_size) in cases.items():
        for mask in range(1 << lanes):
            for base in (32, 64, 4096 - width, VECTOR, MASK, POINTERS):
                data = bytearray(original)
                active = []
                for lane in range(lanes):
                    enabled = bool(mask & (1 << lane))
                    m = MASK + lane * mask_size
                    data[m:m+mask_size] = bytes([255 if enabled else 0]) * mask_size
                    # Duplicate addresses require left-to-right stores.
                    # Reverse the other layouts to catch in-place corruption.
                    offset = base if base in (64, 4096 - width) else base + width * (lanes - 1 - lane)
                    ptr = DATA + offset if enabled else GUARD
                    p = POINTERS + lane * 8
                    data[p:p+8] = ptr.to_bytes(8, "little")
                    if enabled:
                        active.append((VECTOR + lane * width, offset))
                expected = data.copy()
                for reg, mem in active:
                    dst, src = (reg, mem) if op == "gather" else (mem, reg)
                    expected[dst:dst+width] = data[src:src+width]
                cpu.context_restore(initial)
                cpu.mem_write(DATA, bytes(data))
                cpu.reg_write(r0, DATA + VECTOR)
                cpu.reg_write(r1, DATA + POINTERS)
                cpu.reg_write(r2, DATA + MASK)
                cpu.emu_start(addresses[name], end, count=8192)
                if cpu.reg_read(pc) != end or cpu.reg_read(stack) != sp:
                    raise AssertionError((name, base, mask, "invalid return"))
                if cpu.mem_read(DATA, 4096) != expected:
                    raise AssertionError((name, base, mask, "incorrect result"))
                tests += 1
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
            print(f"{target} {flag} O{level}: {count} gather/scatter cases passed", flush=True)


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
            print(f"{target} O{level}: {count} gather/scatter cases passed", flush=True)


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
