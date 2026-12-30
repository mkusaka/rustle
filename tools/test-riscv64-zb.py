"""Run RV64 stdarch byte and carry-less multiplication operations on QEMU."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TARGET = "riscv64gc-unknown-linux-gnu"
SOURCE = """
#![feature(riscv_ext_intrinsics)]
use core::arch::riscv64::{orc_b, clmul, clmulh, clmulr};
use core::hint::black_box;

fn main() {
    for i in 0..512usize {
        let (a, b) = black_box(match i {
            0 => (0, 0),
            1 => (!0, !0),
            2..=65 => (1 << (i - 2), 1 << (65 - i)),
            _ => (0x0000_00ff_0000_0100usize.rotate_left(i as u32) ^ i,
                  0x1032_5577_9bbd_ffffusize.rotate_right((i / 3) as u32)),
        });
        let expected = usize::from_le_bytes(a.to_le_bytes().map(|x| if x == 0 { 0 } else { 255 }));
        let mut product = 0u128;
        for j in 0..64 {
            if b >> j & 1 != 0 { product ^= (a as u128) << j; }
        }
        unsafe {
            assert_eq!(orc_b(a), expected);
            assert_eq!(clmul(a, b), product as usize);
            assert_eq!(clmulh(a, b), (product >> 64) as usize);
            assert_eq!(clmulr(a, b), (product >> 63) as usize);
        }
    }
}
"""
BAD = """
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {
    #[link_name="llvm.riscv.orc.b.i64"]
    fn bad(x: u32) -> u32;
}
#[unsafe(no_mangle)]
pub fn broken(x: u32) -> u32 { unsafe { bad(x) } }
"""


def main(compiler, plugin):
    native = f"host: {TARGET}" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = ["qemu-riscv64", "-cpu", "rv64,zbb=true,zbc=true"]
    if not native:
        runner += ["-L", prefix]
    with tempfile.TemporaryDirectory() as directory:
        opts = dict(cwd=directory, timeout=120, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(directory, "check.rs").write_text(SOURCE)
        Path(directory, "bad.rs").write_text(BAD)
        common = [compiler, "--edition=2024", "--target=" + TARGET, "-Cpanic=abort",
                  "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            for opt in (0, 3):
                for extra in ([], ["-Ctarget-feature=+zbb,+zbc"]):
                    subprocess.run([*common, f"-Zcodegen-backend={backend}", f"-Copt-level={opt}",
                                    *extra, "check.rs"], check=True, **opts)
                    subprocess.run([*runner, "./check"], check=True, **opts)
                print(f"{TARGET} {label} O{opt} local and global Zbb/Zbc passed", flush=True)
        result = subprocess.run([*common, f"-Zcodegen-backend={plugin}", "--crate-type=lib",
                                 "--emit=obj", "bad.rs"], capture_output=True, text=True, **opts)
        if (result.returncode != 1 or "invalid signature for llvm.riscv.orc.b.i64" not in result.stderr
                or "internal compiler error" in result.stderr):
            raise SystemExit(f"Expected malformed orc.b signature rejection: {result.stderr}")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
