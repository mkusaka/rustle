"""Check that GNU as sees the enabled AArch64 CPU and explicit features."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = r"""
#![feature(f16)]
use std::arch::{asm, global_asm};

// compiler_builtins' AArch64 sqrtf16 uses the same half-register form.
#[inline(never)]
fn square_root(mut x: f16) -> f16 {
    unsafe { asm!("fsqrt {x:h}, {x:h}", x = inout(vreg) x, options(pure, nomem, nostack)) }
    x
}

#[target_feature(enable = "fp16")]
unsafe fn local_square_root(mut x: f16) -> f16 {
    unsafe { asm!("fsqrt {x:h}, {x:h}", x = inout(vreg) x, options(pure, nomem, nostack)) }
    x
}

global_asm!(
    ".text",
    ".globl half_root",
    ".type half_root, %function",
    "half_root:",
    "fsqrt h0, h0",
    "ret",
    ".size half_root, .-half_root",
);

// Assembler validation of every other extension in the pinned CPU preset.
#[cfg(full_preset)]
global_asm!(
    ".text",
    "aese v0.16b, v1.16b",
    "sha256h q0, q1, v2.4s",
    "eor3 v0.16b, v1.16b, v2.16b, v3.16b",
    "crc32b w0, w1, w2",
    "sqrdmlah v0.4s, v1.4s, v2.4s",
    "cas x0, x1, [x2]",
    "sdot v0.4s, v1.16b, v2.16b",
    "smmla v0.4s, v1.16b, v2.16b",
);

unsafe extern "C" {
    fn half_root(x: f16) -> f16;
}

fn main() {
    let input = std::hint::black_box(9.0f16);
    assert_eq!(unsafe { local_square_root(input) }, 3.0f16);
    assert_eq!(square_root(input), 3.0f16);
    assert_eq!(unsafe { half_root(input) }, 3.0f16);
}
"""


def main(compiler, plugin):
    with tempfile.TemporaryDirectory() as cwd:
        def build(engine, *flags, check=True):
            return subprocess.run(
                [compiler, "--edition=2024", "--target=aarch64-unknown-linux-gnu",
                 "-Clinker=aarch64-linux-gnu-gcc", "-Zunstable-options", "-Clinker-features=-lld",
                 "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1", "-Zcodegen-backend=" + engine,
                 *flags, "-o", "probe", "-"],
                cwd=cwd, input=SOURCE, text=True, check=check, capture_output=not check, timeout=120,
            )

        for backend, engine in (("LLVM", "llvm"), ("Cranelift", plugin)):
            for flags in (("-Ctarget-feature=+fp16",), ("-Ctarget-cpu=neoverse-v1", "--cfg", "full_preset")):
                build(engine, *flags)
                guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
                subprocess.run(["qemu-aarch64", "-cpu", "max", "-L",
                                guest_lib, "./probe"],
                               cwd=cwd, check=True, timeout=60)
                print(backend, flags[0], "asm and global_asm passed", flush=True)

        # The CPU preset enables FP16. The explicit override must win.
        result = build(plugin, "-Ctarget-cpu=cortex-a76", "-Ctarget-feature=-fp16", check=False)
        if not result.returncode or "fsqrt h0" not in result.stderr or "Failed to assemble" not in result.stderr:
            raise SystemExit("Expected GNU as to reject disabled half arithmetic: " + result.stderr)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
