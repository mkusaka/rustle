"""Run RV64 stdarch byte and carry-less multiplication operations on QEMU."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

TARGETS = ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl")
SOURCE = """
#![feature(riscv_ext_intrinsics)]
use core::arch::riscv64::{orc_b, clmul, clmulh, clmulr, xperm4, xperm8};
use core::hint::black_box;

fn lookup(table: usize, indices: usize, width: usize) -> usize {
    let mask = (1 << width) - 1;
    let mut result = 0;
    for shift in (0..64).step_by(width) {
        let index = (indices >> shift) & mask;
        if index < 64 / width {
            result |= ((table >> (width * index)) & mask) << shift;
        }
    }
    result
}

#[target_feature(enable = "zbkx")]
#[inline(never)]
unsafe fn shuffle(table: usize, indices: usize) -> usize {
    let result: usize;
    unsafe {
        core::arch::asm!("xperm8 {out}, {table}, {idx}", out = out(reg) result,
                         table = in(reg) table, idx = in(reg) indices);
    }
    result
}

#[target_feature(enable = "zbkc")]
#[inline(never)]
unsafe fn halves(a: usize, b: usize) -> (usize, usize) {
    let (lo, hi);
    unsafe {
        core::arch::asm!("clmul {lo}, {a}, {b}", "clmulh {hi}, {a}, {b}",
                         lo = out(reg) lo, hi = out(reg) hi, a = in(reg) a, b = in(reg) b);
    }
    (lo, hi)
}

fn main() {
    for i in 0..512usize {
        let (a, b) = black_box(match i {
            0 => (0, 0),
            1 => (!0, !0),
            66 => (0x0123_4567_89ab_cdef, 0x0001_0203_0405_0607),
            67 => (0x0123_4567_89ab_cdef, 0xfedc_ba98_7654_3210),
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
            assert_eq!(xperm4(a, b), lookup(a, b, 4));
            assert_eq!(xperm8(a, b), lookup(a, b, 8));
            assert_eq!(shuffle(a, b), lookup(a, b, 8));
            assert_eq!(halves(a, b), (product as usize, (product >> 64) as usize));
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


def main(compiler, plugin, target):
    native = "host: riscv64gc-unknown-linux-gnu" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = ["qemu-riscv64", "-cpu", "rv64,zbb=true,zbc=true,zbkx=true"]
    if not native and not target.endswith("-musl"):
        runner += ["-L", prefix]
    with tempfile.TemporaryDirectory() as directory:
        opts = dict(cwd=directory, timeout=120, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(directory, "check.rs").write_text(SOURCE)
        Path(directory, "bad.rs").write_text(BAD)
        common = [compiler, "--edition=2024", "--target=" + target, "-Cpanic=abort",
                  "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
        if target.endswith("-musl"):
            common.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            for opt in (0, 3):
                for extra in ([], ["-Ctarget-feature=+zbb,+zbc,+zbkx"], ["-Ctarget-feature=+zbkc"]):
                    subprocess.run([*common, f"-Zcodegen-backend={backend}", f"-Copt-level={opt}",
                                    *extra, "check.rs"], check=True, **opts)
                    subprocess.run([*runner, "./check"], check=True, **opts)
                print(f"{target} {label} O{opt} local and global Zbb/Zbc/Zbkc/Zbkx passed", flush=True)
        result = subprocess.run([*common, f"-Zcodegen-backend={plugin}", "--crate-type=lib",
                                 "--emit=obj", "bad.rs"], capture_output=True, text=True, **opts)
        if (result.returncode != 1 or "invalid signature for llvm.riscv.orc.b.i64" not in result.stderr
                or "internal compiler error" in result.stderr):
            raise SystemExit(f"Expected malformed orc.b signature rejection: {result.stderr}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=TARGETS, default=TARGETS[0])
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)
