"""Build core and alloc from source, link a Rust staticlib and run its exports."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_ARCH_RISCV, UC_MODE_ARM, UC_MODE_RISCV64
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                 UC_ARM64_REG_X0, UC_ARM64_REG_X29)
from unicorn.riscv_const import (UC_RISCV_REG_RA, UC_RISCV_REG_PC, UC_RISCV_REG_SP,
                                 UC_RISCV_REG_A0, UC_RISCV_REG_S0, UC_RISCV_REG_MSTATUS)

STACK, END = 0x810000, 0x900000
MASK = (1 << 64) - 1
MANIFEST = """[package]
name = "rustle_probe"
version = "0.0.0"
edition = "2024"

[workspace]

[lib]
crate-type = ["staticlib"]
"""


def build(work, compiler, plugin, arch):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    target = ("riscv64gc" if arch == "riscv64" else arch) + "-unknown-linux-gnu"
    linker = arch + "-linux-gnu-ld"
    (work / "Cargo.toml").write_text(MANIFEST)
    (work / "src").mkdir()
    (work / "src/lib.rs").write_bytes(Path(__file__).with_suffix(".rs").read_bytes())
    flags = ["-Cpanic=abort", f"-Zcodegen-backend={plugin}", f"-Clinker={linker}", "-Zinline-mir"]
    libs = [str(root / "lib")]
    if os.environ.get("LD_LIBRARY_PATH"):
        libs.append(os.environ["LD_LIBRARY_PATH"])
    env = dict(os.environ, RUSTC=str(compiler), CARGO_TARGET_DIR=str(work / "target"),
               CARGO_INCREMENTAL="0", CARGO_PROFILE_DEV_DEBUG="0",
               LD_LIBRARY_PATH=os.pathsep.join(libs), CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags))
    subprocess.run([root / "bin/cargo", "build", "--config",
                    root / "lib/rustlib/src/rust/library/.cargo/config.toml",
                    "-Zbuild-std=core,alloc", "-Zbuild-std-features=compiler-builtins-mem",
                    "--offline", "--target", target, "--lib"], env=env, cwd=work, check=True)
    archive = work / "target" / target / "debug/librustle_probe.a"
    binary = work / "probe.elf"
    subprocess.run([linker, "--gc-sections", "--no-relax", "-e", "reduce",
                    "-u", "send_cursor", "-u", "read_cursor", archive, "-o", binary],
                   cwd=work, env=env, check=True)
    return binary


def check(binary, arch):
    if arch == "riscv64":
        cpu_args = UC_ARCH_RISCV, UC_MODE_RISCV64
        ra, pc, sp = UC_RISCV_REG_RA, UC_RISCV_REG_PC, UC_RISCV_REG_SP
        first, fp = UC_RISCV_REG_A0, UC_RISCV_REG_S0
        machine = "EM_RISCV"
    else:
        cpu_args = UC_ARCH_ARM64, UC_MODE_ARM
        ra, pc, sp = UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP
        first, fp = UC_ARM64_REG_X0, UC_ARM64_REG_X29
        machine = "EM_AARCH64"
    with binary.open("rb") as stream:
        elf = ELFFile(stream)
        if elf.elfclass != 64 or not elf.little_endian or elf.header.e_machine != machine:
            raise AssertionError(f"unexpected {arch} executable")
        segments = [(s.header.p_vaddr, s.data()) for s in elf.iter_segments()
                    if s.header.p_type == "PT_LOAD"]
        symbols = {s.name: s.entry.st_value for s in elf.get_section_by_name(".symtab").iter_symbols()}

    def execute(name, *args):
        # A new image per invocation resets the fixture's bump allocator.
        cpu = Uc(*cpu_args)
        cpu.mem_map(0x1000, END)
        for addr, data in segments:
            if data:
                cpu.mem_write(addr, data)
        if arch == "riscv64":
            cpu.reg_write(UC_RISCV_REG_MSTATUS, 3 << 13)
        cpu.reg_write(sp, STACK)
        cpu.reg_write(ra, END)
        cpu.reg_write(fp, 0x123450)
        for i, value in enumerate(args):
            cpu.reg_write(first + i, value)
        cpu.emu_start(symbols[name], END, count=80_000_000)
        if cpu.reg_read(pc) != END or cpu.reg_read(sp) != STACK or cpu.reg_read(fp) != 0x123450:
            raise AssertionError((arch, name, args, "invalid return", hex(cpu.reg_read(pc))))
        return cpu.reg_read(first)

    def rotate(value, shift):
        shift %= 64
        return ((value << shift) | (value >> (64 - shift))) & MASK

    for seed in (0, 1, 0x123456789AABCDEF, MASK):
        for n in (0, 1, 7, 31, 64, 129, 512):
            actual = execute("reduce", seed, n)
            expected = 0
            for value in sorted(rotate(seed, i) for i in range(n)):
                expected = (rotate(expected, 7) + value) & MASK
            if actual != expected:
                raise AssertionError((arch, "Vec", seed, n, actual, expected))
        actual = execute("send_cursor", symbols["read_cursor"], seed, 42, seed >> 1)
        expected = (seed + 2 * (seed >> 1)) & MASK
        if actual != expected:
            raise AssertionError((arch, "VaList", seed, actual, expected))
    print(f"{arch} passed 28 Vec and 4 VaList calls using Cargo-built core and alloc")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=("aarch64", "riscv64"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        image = build(Path(folder), args.compiler.resolve(strict=True),
                      args.plugin.resolve(strict=True), args.arch)
        check(image, args.arch)
