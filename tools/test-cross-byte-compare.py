"""Check unaligned raw_eq and freestanding compiler-builtins comparisons."""
import argparse
from io import BytesIO
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import (Uc, UC_ARCH_ARM64, UC_ARCH_RISCV, UC_MODE_ARM, UC_MODE_RISCV64,
                     UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ)
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_LR,
                                UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2)
from unicorn.riscv_const import (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_A2, UC_RISCV_REG_PC,
                                 UC_RISCV_REG_RA, UC_RISCV_REG_SP, UC_RISCV_REG_MSTATUS)

gnu_linker = runpy.run_path(str(Path(__file__).with_name("gnu_linker.py")))["gnu_linker"]
DATA, END, SP = 0xB0000, 0xC0000, 0xD0000


def fixture(builtins):
    lines = ["#![feature(core_intrinsics)]", "#![no_std]"]
    sizes = [0, 1, 2, 4, 8, 16]
    if builtins:
        sizes.extend([3, 7, 17, 33, 257])
        lines.append("""
#![feature(compiler_builtins)]
#![compiler_builtins]
#![no_builtins]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_cmp(a: *const u8, b: *const u8, n: usize) -> i32 {
    unsafe { core::intrinsics::compare_bytes(a, b, n) }
}
""")
    for size in sizes:
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_eq_{size}(a: &[u8; {size}], b: &[u8; {size}]) -> bool {{
    unsafe {{ core::intrinsics::raw_eq(a, b) }}
}}
""")
    return "\n".join(lines).encode(), sizes


def link(compiler, plugin, target, level, source):
    arm = target.startswith("aarch64")
    # Higher MIR optimization levels can replace raw_eq with ordinary loads.
    opts = ["-Ctarget-feature=+strict-align"] if arm else []
    with tempfile.TemporaryDirectory() as cwd:
        subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", target, "-Zmir-opt-level=0",
                        "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                        *opts, "--emit=obj", "-o", "cmp.o", "-"],
                       cwd=cwd, input=source, check=True, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        subprocess.run([gnu_linker(target), "--no-relax", "--no-undefined", "-static", "-Ttext=0x20000",
                        "-e", "send_eq_0", "-o", "cmp.elf", "cmp.o"], cwd=cwd, check=True)
        elf = ELFFile(BytesIO(Path(cwd, "cmp.elf").read_bytes()))
    if arm:
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        regs = (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_PC, UC_ARM64_REG_SP)
        cpu.reg_write(UC_ARM64_REG_LR, END)
    else:
        cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
        regs = (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_A2, UC_RISCV_REG_PC, UC_RISCV_REG_SP)
        cpu.reg_write(UC_RISCV_REG_MSTATUS, 3 << 13)
        cpu.reg_write(UC_RISCV_REG_RA, END)
    cpu.reg_write(regs[-1], SP)
    cpu.mem_map(0x10000, SP - 0x10000)
    cpu.mem_unmap(DATA + 4096, 4096)
    for segment in elf.iter_segments():
        if segment["p_type"] == "PT_LOAD":
            cpu.mem_write(segment["p_vaddr"], segment.data())
    return cpu, regs, {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}


def exercise(cpu, regs, addresses, sizes, builtins):
    r0, r1, r2, pc, stack = regs
    initial = cpu.context_save()
    accesses = []
    cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                 lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr - DATA, size)),
                 begin=DATA, end=DATA + 4095)
    tests = 0
    for size in sizes:
        names = [f"send_eq_{size}"]
        if builtins:
            names.append("send_cmp")
        for skew in range(16):
            # Same argument, disjoint buffers and a range ending at the guard page.
            for lhs, rhs in ((32 + skew, 1024 + 15 - skew), (32 + skew, 32 + skew), (32 + skew, 4096 - size)):
                positions = [None]
                if lhs != rhs and size:
                    positions.extend(range(size) if not skew and size <= 33 else [size - 1])
                for diff in positions:
                    data = bytearray(4096)
                    data[lhs:lhs+size] = data[rhs:rhs+size] = bytes(i % 256 for i in range(size))
                    if diff is not None:
                        data[lhs + diff], data[rhs + diff] = (0xff, 0) if skew % 2 else (0, 0x80)
                        if diff + 1 < size:
                            data[lhs + diff + 1] = 0xff
                    for name in names:
                        cpu.context_restore(initial)
                        cpu.mem_write(DATA, bytes(data))
                        cpu.reg_write(r0, DATA + lhs)
                        cpu.reg_write(r1, DATA + rhs)
                        cpu.reg_write(r2, size)
                        accesses.clear()
                        cpu.emu_start(addresses[name], END, count=12000)
                        if cpu.reg_read(pc) != END or cpu.reg_read(stack) != SP:
                            raise AssertionError((name, lhs, rhs, "invalid return"))
                        result = cpu.reg_read(r0)
                        if name == "send_cmp":
                            signed = (result + 2**31) % 2**32 - 2**31
                            actual = (signed > 0) - (signed < 0)
                            expected = 0 if diff is None else (1 if skew % 2 else -1)
                        else:
                            actual, expected = result & 255, int(diff is None)
                        if actual != expected:
                            raise AssertionError((name, size, lhs, rhs, diff, actual, expected))
                        for access, offset, width in accesses:
                            if access != UC_MEM_READ or offset % width:
                                raise AssertionError((name, lhs, rhs, offset, width))
                            if not any(base <= offset and offset + width <= base + size for base in (lhs, rhs)):
                                raise AssertionError((name, lhs, rhs, "out-of-bounds", offset, width))
                        tests += 1
    return tests


def main(compiler, plugin, builtins):
    source, sizes = fixture(builtins)
    for arch in ("aarch64", "riscv64gc"):
        for libc in ("gnu", "musl"):
            target = f"{arch}-unknown-linux-{libc}"
            for level in (0, 3):
                cpu, regs, addresses = link(compiler, plugin, target, level, source)
                count = exercise(cpu, regs, addresses, sizes, builtins)
                print(f"{target} O{level} builtins={builtins}: {count} comparison cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--ordinary", action="store_true", help="only check ordinary raw_eq power-of-two loads")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), not args.ordinary)
