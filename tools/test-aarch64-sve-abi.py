"""Ensure unsupported SVE signatures diagnose the type instead of crashing."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

BASE = """
#![no_std]
#![feature(stdarch_aarch64_sve)]
#![allow(improper_ctypes_definitions)]
use core::arch::aarch64::*;
#[unsafe(no_mangle)]
#[target_feature(enable = "sve")]
pub unsafe extern "C" fn probe"""


def main(compiler, plugin):
    with tempfile.TemporaryDirectory() as cwd:
        for ty in ("svbool_t", "svuint8_t", "svuint64_t"):
            for signature in (f"(_: {ty}) {{}}", f"() -> {ty} {{ loop {{}} }}"):
                for level in (0, 3):
                    cmd = [compiler, "--edition=2024", "--target=aarch64-unknown-linux-gnu",
                           "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                           "-Zcodegen-backend=" + plugin, "--emit=obj", "-o", "test.o", "-"]
                    result = subprocess.run(cmd, input=BASE + signature, cwd=cwd, text=True, capture_output=True,
                                            env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
                    if (not result.returncode or "AArch64 scalable-vector ABI" not in result.stderr
                            or ty not in result.stderr or "panicked at" in result.stderr
                            or "internal compiler error" in result.stderr):
                        raise AssertionError((signature, level, result.returncode, result.stderr[:400]))
    print("12 unsupported SVE argument and return signatures diagnosed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)))
