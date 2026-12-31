"""Count real RV64 volatile reads and writes, including discarded results."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_RISCV, UC_MODE_RISCV64, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, Uc
from unicorn.riscv_const import (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_A2, UC_RISCV_REG_PC,
                                 UC_RISCV_REG_RA, UC_RISCV_REG_SP, UC_RISCV_REG_MSTATUS)

abi = runpy.run_path(str(Path(__file__).with_name("test-riscv64-abi.py")))
BASE, END, STACK = (abi[name] for name in ("CALLEE", "END", "STACK"))
DATA = END + 4096


def fixture():
    src = ["#![no_std]\n#![feature(core_intrinsics, f16, f128)]\n#![allow(internal_features)]",
           "use core::intrinsics::*;"]
    cases = []
    for ty in ("u8", "i16", "u32", "i64", "u128", "f16", "f32", "f64", "f128"):
        size = int(ty[1:]) // 8
        for skew, prefix in ((0, ""), (1, "unaligned_")):
            name = f"read_{ty}_{skew}"
            src.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(src: *const {ty}, dst: *mut {ty}) {{
    unsafe {{
        {prefix}volatile_load(src);
        let first = {prefix}volatile_load(src);
        {prefix}volatile_store(dst, first);
        {prefix}volatile_store(dst, first);
    }}
}}
""")
            cases.append((name, size, skew))
    for size in (17, 24, 33, 63):
        for skew, prefix in ((0, ""), (1, "unaligned_")):
            name = f"read_array_{size}_{skew}"
            src.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(src: *const [u8; {size}], dst: *mut [u8; {size}]) {{
    unsafe {{
        {prefix}volatile_load(src);
        let first = {prefix}volatile_load(src);
        {prefix}volatile_store(dst, first);
        {prefix}volatile_store(dst, first);
    }}
}}
""")
            cases.append((name, size, skew))
    for op, intrinsic in (("fill", "volatile_set_memory"), ("move", "volatile_copy_memory"),
                          ("copy", "volatile_copy_nonoverlapping_memory")):
        arg = "u8" if op == "fill" else "*const u32"
        src.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_{op}(dst: *mut u32, src: {arg}, n: usize) {{
    unsafe {{ {intrinsic}(dst, src, n); }}
}}
""")
    return "\n".join(src).encode(), cases


def execute(image, entry, name, size, skew):
    cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
    cpu.mem_map(BASE, STACK - BASE + 4096)
    cpu.mem_write(BASE, image)
    src, dst = DATA + skew, DATA + 64 + skew
    pattern = bytes(range(128, 128 + size))
    cpu.mem_write(src, pattern)
    events = []

    def record(cpu, access, addr, width, value, user):
        events.append(("R" if access == UC_MEM_READ else "W", addr, width))

    cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, record, begin=DATA, end=DATA + 127)
    for reg, val in ((UC_RISCV_REG_MSTATUS, 3 << 13), (UC_RISCV_REG_SP, STACK),
                     (UC_RISCV_REG_RA, END), (UC_RISCV_REG_A0, src), (UC_RISCV_REG_A1, dst)):
        cpu.reg_write(reg, val)
    cpu.emu_start(entry, END, count=10000)
    assert cpu.reg_read(UC_RISCV_REG_PC) == END and cpu.reg_read(UC_RISCV_REG_SP) == STACK, name
    assert cpu.mem_read(dst, size) == pattern, name
    width = 1 if skew or size > 16 else min(size, 8)
    expected = [(op, base + i, width) for op, base in (("R", src), ("W", dst))
                for _ in range(2) for i in range(0, size, width)]
    if size > 16:
        # The result place can be above or below the data. Both directions
        # are valid as long as each access is a complete byte permutation.
        assert len(events) == 4 * size
        for i in range(0, len(events), size):
            part = events[i:i + size]
            assert part == expected[i:i + size] or part[::-1] == expected[i:i + size], (name, part)
    else:
        assert events == expected, (name, events, expected)


def bulk(code):
    count = 0
    for op in ("move", "copy", "fill"):
        image, entry = code["read_" + op]
        for n in (0, 1, 2, 7, 16):
            for delta in ((-64, -4, 0, 4, 64) if op == "move" else (-64, 64)):
                src, dst = DATA + 80, DATA + 80 + delta
                buf = bytearray(range(224))
                cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
                cpu.mem_map(BASE, STACK - BASE + 4096)
                cpu.mem_write(BASE, image)
                cpu.mem_write(DATA, bytes(buf))
                events = []

                def trace(cpu, access, addr, width, value, user):
                    events.append(("R" if access == UC_MEM_READ else "W", addr, width))

                cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, trace, begin=DATA, end=DATA + 255)
                for reg, val in ((UC_RISCV_REG_SP, STACK), (UC_RISCV_REG_RA, END),
                                 (UC_RISCV_REG_A0, dst), (UC_RISCV_REG_A1, 0xd3 if op == "fill" else src),
                                 (UC_RISCV_REG_A2, n)):
                    cpu.reg_write(reg, val)
                cpu.emu_start(entry, END, count=10000)
                length = 4 * n
                expected = []
                order = range(length)
                if op == "move" and delta > 0:
                    order = reversed(order)
                for offset in order:
                    if op != "fill":
                        expected.append(("R", src + offset, 1))
                    expected.append(("W", dst + offset, 1))
                value = bytes([0xd3]) * length if op == "fill" else buf[80:80 + length]
                buf[80 + delta:80 + delta + length] = value
                assert cpu.reg_read(UC_RISCV_REG_PC) == END and cpu.reg_read(UC_RISCV_REG_SP) == STACK
                assert cpu.mem_read(DATA, len(buf)) == buf, (op, n, delta)
                assert events == expected, (op, n, delta, events)
                count += 1
    return count


def main(compiler, plugin):
    source, cases = fixture()
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"):
        for opt in ("0", "3"):
            with tempfile.TemporaryDirectory() as cwd:
                subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target", target,
                                "-Cpanic=abort", "--crate-type=lib", f"-Copt-level={opt}",
                                "--emit=obj", "-o", "probe.o", "-"], cwd=cwd, input=source, check=True,
                               env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=90)
                subprocess.run([abi["gnu_linker"](target), "--no-relax", "-Ttext=" + hex(BASE),
                                "-e", "0", "probe.o", "-o", "probe"], cwd=cwd, check=True, timeout=30)
                with Path(cwd, "probe").open("rb") as stream:
                    code = abi["extract_code"](ELFFile(stream), True)
                for name, size, skew in cases:
                    execute(*code[name], name, size, skew)
                print(f"{target} O{opt} passed {len(cases)} value and {bulk(code)} bulk volatile traces")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
