"""Check RV64GC floating-point operands, unwind edges and ISA-specific assembly."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![feature(f16)]
use std::{arch::asm, hint::black_box};

#[inline(never)]
fn check(h: f16, s: f32, d: f64) {
    let (half, single, double): (u64, u64, u64);
    let (oh, os, od): (f16, f32, f64);
    unsafe {
        // Read the full register without a floating conversion. Even a
        // signaling NaN must retain its payload in the low bits.
        asm!("fmv.x.d {half}, {h}", "fmv.x.d {single}, {s}", "fmv.x.d {double}, {d}",
             "fmv.d {oh}, {h}", "fmv.d {os}, {s}", "fmv.d {od}, {d}",
             h = in(freg) h, s = in(freg) s, d = in(freg) d,
             half = out(reg) half, single = out(reg) single, double = out(reg) double,
             oh = out(freg) oh, os = out(freg) os, od = out(freg) od,
             options(nostack, nomem));
    }
    assert_eq!(half, 0xffff_ffff_ffff_0000 | u64::from(h.to_bits()));
    assert_eq!(single, 0xffff_ffff_0000_0000 | u64::from(s.to_bits()));
    assert_eq!(double, d.to_bits());
    assert_eq!(oh.to_bits(), h.to_bits());
    assert_eq!(os.to_bits(), s.to_bits());
    assert_eq!(od.to_bits(), d.to_bits());
}

fn main() {
    // Includes signed zeros, subnormals, infinities and signaling NaNs.
    for bits in [0, 0x8000, 1, 0x4300, 0xc012, 0x7c00, 0xfc00, 0x7c01, 0x7e42] {
        let h = f16::from_bits(bits);
        let s = f32::from_bits(match bits {
            0x7c01 => 0x7f80_0001,
            0x7e42 => 0x7fc0_beef,
            _ => (h as f32).to_bits(),
        });
        check(black_box(h), black_box(s), black_box(-2.5));
    }
    let mut x = black_box(1.25f32);
    let mut y = black_box(-2.5f64);
    let mut h = black_box(3.5f16);
    let half: u64;
    unsafe {
        asm!("fadd.s fs0, fs0, fs0", "fadd.d fs1, fs1, fs1", "fmv.x.d {half}, fs2",
             half = out(reg) half, inout("fs0") x, inlateout("fs1") y, inout("fs2") h,
             options(nostack, nomem));
    }
    assert_eq!((x, y), (2.5, -5.0));
    assert_eq!(half, 0xffff_ffff_ffff_4300);
    assert_eq!(h.to_bits(), 0x4300);
}
"""


EXTENSIONS = """
#[cfg(local)]
#[target_feature(enable = "zbb")]
#[inline(never)]
unsafe fn local(x: usize) -> usize {
    let result: usize;
    unsafe { core::arch::asm!("clz {dst}, {src}", dst = out(reg) result, src = in(reg) x); }
    result
}

#[cfg(global)]
core::arch::global_asm!(".text", ".globl global", "global:", "clz a0, a0", "ret");
#[cfg(global)]
unsafe extern "C" {fn global(x: usize) -> usize;}
fn main() {
    #[cfg(local)]
    assert_eq!(unsafe { local(32) }, 58);
    #[cfg(global)]
    assert_eq!(unsafe { global(32) }, 58);
}
"""


def main(compiler, plugin):
    target = "riscv64gc-unknown-linux-gnu"
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = [] if native else ["qemu-riscv64", "-L", prefix]
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=120, check=True, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "check.rs").write_text(SOURCE)
        Path(tmp, "extensions.rs").write_text(EXTENSIONS)
        fixtures = (
            ("freg", "check.rs", []),
            ("unwind", Path(__file__).with_name("test-asm-unwind.rs").resolve(), []),
            ("function", "extensions.rs", ["--cfg", "local"]),
            ("module", "extensions.rs", ["--cfg", "global", "-Ctarget-feature=+zbb"]),
            ("CPU", "extensions.rs", ["--cfg", "global", "-Ctarget-cpu=sifive-p550"]),
        )
        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            for opt in (0, 3):
                for case, source, flags in fixtures:
                    subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                    "--edition=2024", "-Ccodegen-units=1", f"-Copt-level={opt}",
                                    f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd", *flags, source, "-o", "check"], **opts)
                    subprocess.run([*runner, "./check"], **opts)
                    print(f"{target} {label} O{opt} assembly {case} passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
