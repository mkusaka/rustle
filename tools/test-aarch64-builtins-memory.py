"""Build rust-src's compiler-builtins memory module and run it freestanding."""
import argparse
from io import BytesIO
from pathlib import Path
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2)

DATA, END, SP = 0x30000, 0x800000, 0x810000
SYMBOLS = ("memcpy", "memmove", "memset", "memcmp", "bcmp", "strlen", "wcslen")
LENGTHS = (0, 1, 2, 3, 7, 8, 15, 16, 17, 23, 24, 31, 32, 33, 64, 127, 257)


def fixture(compiler):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    src = sysroot / "lib/rustlib/src/rust/library/compiler-builtins/compiler-builtins/src"
    if not (src / "mem/mod.rs").is_file():
        raise SystemExit(f"rust-src compiler-builtins module required at {src}")
    return f"""
#![no_std]
#![no_builtins]
#![feature(compiler_builtins, linkage, rustc_attrs)]
#![compiler_builtins]
#![allow(internal_features)]
mod support {{ pub use core::hint::cold_path; }}
#[macro_use]
#[path=r"{src / 'macros.rs'}"] mod macros;
#[path=r"{src / 'mem/mod.rs'}"] pub mod mem;
""".encode()


def link(compiler, plugin, source, linker, strict, level):
    with tempfile.TemporaryDirectory() as cwd:
        flags = ["-Ctarget-feature=+strict-align"] if strict else ["--cfg", "mem_unaligned"]
        subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target=aarch64-unknown-linux-gnu",
                        "--edition=2024", "-Cpanic=abort", "--crate-type=lib", "--emit=obj=builtins.o",
                        "-Awarnings", f"-Copt-level={level}", "-Coverflow-checks=off", "-Cdebug-assertions=off",
                        "--cfg", 'feature="mem"', "--cfg", 'feature="compiler-builtins"',
                        "--cfg", 'feature="unmangled-names"', *flags, "-"],
                       input=source, check=True, cwd=cwd)
        retain = [arg for symbol in SYMBOLS for arg in ("-u", symbol)]
        subprocess.run([linker, "-static", "--no-undefined", "--gc-sections", *retain,
                        "-e", "memcpy", "builtins.o", "-o", "builtins.elf"], check=True, cwd=cwd)
        return Path(cwd, "builtins.elf").read_bytes()


def machine(data):
    elf = ELFFile(BytesIO(data))
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, SP - 0x10000)
    for segment in elf.iter_segments():
        if segment["p_type"] == "PT_LOAD":
            cpu.mem_write(segment["p_vaddr"], segment.data())
    cpu.reg_write(UC_ARM64_REG_SP, SP)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    return cpu, {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}


def exercise(data, strict):
    cpu, addresses = machine(data)
    saved = cpu.context_save()
    accesses = []
    cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                 lambda cpu, op, addr, size, value, ctx: accesses.append((op, addr - DATA, size)),
                 begin=DATA, end=DATA + 1023)

    def call(name, buf, arg0, arg1, n):
        cpu.context_restore(saved)
        cpu.mem_write(DATA, bytes(buf))
        cpu.reg_write(UC_ARM64_REG_X0, arg0)
        cpu.reg_write(UC_ARM64_REG_X1, arg1)
        cpu.reg_write(UC_ARM64_REG_X2, n)
        accesses.clear()
        cpu.emu_start(addresses[name], END, count=200000)
        if cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != SP:
            raise AssertionError((name, n, "recursion or invalid return"))
        if strict and any(addr % width for _, addr, width in accesses):
            raise AssertionError((name, n, "misaligned access", accesses[:5]))
        return cpu.reg_read(UC_ARM64_REG_X0)

    tests = 0
    original = bytes((i * 29 + (i >> 8)) % 256 for i in range(1024))
    for n in LENGTHS:
        for name in ("memcpy", "memmove", "memset"):
            pairs = [(32 + i, 512 + (i * 5 + 1) % 16) for i in range(16)]
            if name == "memmove":
                pairs += [(32, 32), (32, 33), (33, 32), (32, 39), (39, 32)]
            for dst, src in pairs:
                expected = bytearray(original)
                fill = name == "memset"
                expected[dst:dst+n] = bytes([0x81]) * n if fill else expected[src:src+n]
                result = call(name, original, DATA + dst, 0x181 if fill else DATA + src, n)
                if result != DATA + dst or cpu.mem_read(DATA, 1024) != expected:
                    raise AssertionError((name, n, dst, src, "payload or guards"))
                for op, addr, width in accesses:
                    base = src if op == UC_MEM_READ else dst
                    if not base <= addr <= base + n - width:
                        raise AssertionError((name, n, dst, src, op, addr, width))
                tests += 1
        for name in ("memcmp", "bcmp"):
            for difference in (0, -1, 1):
                buf = bytearray(1024)
                if n:
                    buf[n - 1], buf[512 + n - 1] = 128 + difference, 128
                result = call(name, buf, DATA, DATA + 512, n) & 0xffffffff
                signed = result if result < (1 << 31) else result - (1 << 32)
                if name == "bcmp":
                    if bool(signed) != bool(difference and n):
                        raise AssertionError((name, n, difference, signed))
                elif (signed > 0) - (signed < 0) != (difference if n else 0):
                    raise AssertionError((name, n, difference, signed))
                tests += 1
        for name, size in (("strlen", 1), ("wcslen", 4)):
            if (n + 1) * size > 1024:
                continue
            buf = b"\x81" * (n * size) + bytes(size)
            if call(name, buf, DATA, 0, 0) != n:
                raise AssertionError((name, n))
            tests += 1
    return tests


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    source = fixture(compiler)
    for strict in (False, True):
        for level in (0, 3):
            data = link(compiler, plugin, source, linker, strict, level)
            count = exercise(data, strict)
            print(f"{strict=} O{level}: {count} compiler-builtins memory cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
