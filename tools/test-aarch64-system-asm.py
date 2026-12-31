"""Check the GNU assembler names for Rust's rand and mte features."""
import argparse
from io import BytesIO
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile

SOURCE = b"""
#![no_std]
use core::arch::{asm, global_asm};

#[unsafe(no_mangle)]
#[target_feature(enable = "rand,mte")]
pub unsafe fn local() -> u64 {
    let value: u64;
    unsafe {
        asm!("mrs {value}, rndr", "addg {value}, {value}, #0, #1",
             value = out(reg) value, options(nostack))
    };
    value
}

#[cfg(module)]
global_asm!(".text", ".globl raw_ops", "raw_ops:", "mrs x0, rndrrs", "addg x0, x0, #0, #15", "ret");
"""


def words(cwd):
    members = subprocess.check_output(["ar", "t", "libprobe.rlib"], cwd=cwd, text=True).splitlines()
    for member in members:
        if member.endswith(".o"):
            data = subprocess.check_output(["ar", "p", "libprobe.rlib", member], cwd=cwd)
            for section in ELFFile(BytesIO(data)).iter_sections():
                if section["sh_flags"] & 4:
                    for word, in struct.iter_unpack("<I", section.data()):
                        yield word


def main(compiler, plugin):
    modes = ((), ("--cfg", "module", "-Ctarget-feature=+rand,+mte"),
             ("--cfg", "module", "-Ctarget-cpu=neoverse-v2"))
    for flags in modes:
        with tempfile.TemporaryDirectory() as cwd:
            subprocess.run([compiler, "--edition=2024", "--target=aarch64-unknown-linux-gnu",
                            "--crate-name=probe", "--crate-type=rlib", "-Cpanic=abort", "-Awarnings",
                            "-Ccodegen-units=1", "-Clinker=aarch64-linux-gnu-gcc", "-Copt-level=3",
                            "-Zcodegen-backend=" + plugin, *flags, "-"], input=SOURCE, cwd=cwd, check=True,
                           env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
            code = set(words(cwd))
            if not any(w & ~31 == 0xd53b2400 for w in code) or not any(w & ~1023 == 0x91800400 for w in code):
                raise AssertionError((flags, "missing inline RNDR or ADDG"))
            if flags and not {0xd53b2420, 0x91803c00} <= code:
                raise AssertionError((flags, "missing global RNDRRS or ADDG"))
            print(f"AArch64 {flags or 'function-local'}: rand and mte assembled", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)))
