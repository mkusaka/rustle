#!/usr/bin/env python3
"""Check interrupt symbol addresses and diagnostics without executing any handler."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HEADER = """#![no_std]
#![feature(abi_x86_interrupt)]
"""
SYMBOLS = """
#[unsafe(naked)]
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn handler_one(_: u64) {
    core::arch::naked_asm!("nop")
}
#[unsafe(naked)]
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn handler_two(_: u64, _: u64) {
    core::arch::naked_asm!("nop", "nop")
}
unsafe extern "x86-interrupt" {
    fn handler_import(frame: u64);
}
#[unsafe(no_mangle)]
pub static LOCAL: extern "x86-interrupt" fn(u64) = handler_one;
#[unsafe(no_mangle)]
pub static TWO: extern "x86-interrupt" fn(u64, u64) = handler_two;
#[unsafe(no_mangle)]
pub static FOREIGN: unsafe extern "x86-interrupt" fn(u64) = handler_import;
"""

REJECT = (
    ('#[unsafe(no_mangle)] pub extern "x86-interrupt" fn ordinary(_: u64) {}',
     "Cranelift requires a naked definition for x86-interrupt handlers"),
    (SYMBOLS + "pub fn call() { handler_one(0); }", "cannot be called"),
    (SYMBOLS + "pub fn call_ptr() { unsafe { FOREIGN(0) } }", "cannot be called"),
)


def check(compiler, backend):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
           "-Ccodegen-units=1", "-Cpanic=abort", "--emit=obj"]
    with tempfile.TemporaryDirectory() as folder:
        def build(source, output, level=0):
            return subprocess.run([*cmd, f"-Copt-level={level}", "-o", output, "-"],
                                  input=HEADER + source, text=True, capture_output=True,
                                  cwd=folder, env=env, timeout=120)

        def inspect(flag, obj):
            return subprocess.check_output(["readelf", "-W", flag, obj], text=True,
                                           cwd=folder, env=env, timeout=30)

        for level in (0, 3):
            obj = f"handler-{level}.o"
            if build(SYMBOLS, obj, level).returncode:
                raise SystemExit("Could not emit x86-interrupt address relocations")
            symbols = [line.split() for line in inspect("-s", obj).splitlines()]
            relocs = inspect("-r", obj)
            for name, size in (("handler_one", 1), ("handler_two", 2), ("handler_import", 0)):
                rows = [row for row in symbols if len(row) == 8 and row[-1] == name]
                if len(rows) != 1 or (rows[0][6] == "UND") != (size == 0):
                    raise SystemExit(f"Unexpected definition for {name}")
                if size and rows[0][2:5] != [str(size), "FUNC", "GLOBAL"]:
                    raise SystemExit(f"Unexpected generated body for {name}")
                if not any("R_X86_64_64" in line and name in line.split()
                           for line in relocs.splitlines()):
                    raise SystemExit(f"Missing address relocation for {name}")

        for index, (source, message) in enumerate(REJECT):
            obj = Path(folder) / f"invalid-{index}.o"
            result = build(source, obj)
            if (result.returncode != 1 or obj.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit(f"Expected clean rejection of interrupt case {index}")


if __name__ == "__main__":
    check(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
