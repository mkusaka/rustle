"""Exercise the pinned autodiff macro, tuple ABI and rejection paths."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

HEADER = """
#![feature(autodiff)]
#![allow(incomplete_features)]
use core::autodiff::*;
use std::hint::black_box;
"""
POSITIVE = HEADER + """
#[autodiff_forward(dpoly, Dual, Const, Dual)]
#[inline(never)]
fn poly(x: f64, bias: f64) -> f64 { -(x*x) + 3.0*x - bias }

#[autodiff_forward(dquot, Dual, Dual, DualOnly)]
#[inline(never)]
fn quot(x: f32, y: f32) -> f32 { x/y }

#[autodiff_forward(dlinear, Const, Dual, Dual)]
fn linear(x: f32, y: f32) -> f32 { x*y }

#[autodiff_forward(dbias, Dual, Const, Dual)]
fn bias(_x: f64, b: f64) -> f64 { b }

fn main() {
    assert_eq!(dpoly(black_box(4.), 2., 5.), (-9., -10.));
    assert_eq!(dquot(black_box(6.), 5., 2., 1.), 1.);
    assert_eq!(dlinear(black_box(3.), 4., 0.5), (12., 1.5));
    assert_eq!(dbias(black_box(4.), 1., 3.), (3., 0.));
}
"""
BRANCH = HEADER + """
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { if x > 0. { x } else { -x } }
fn main() { black_box(df(black_box(2.), 1.)); }
"""
REVERSE = HEADER + """
#[autodiff_reverse(df, Active, Active)]
fn f(x: f64) -> f64 { x*x }
fn main() { black_box(df(black_box(2.), 1.)); }
"""

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-name=ad_probe"]
enable = "-Zautodiff=Enable"
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as directory:
    exe = Path(directory) / "probe"
    for opt in ("0", "3"):
        built = subprocess.run([*cmd, enable, "-Copt-level=" + opt, "-Clinker=gcc",
                        "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-o", exe, "-"],
                       cwd=directory, env=env, text=True, input=POSITIVE, capture_output=True)
        if built.returncode:
            print([line for line in built.stderr.splitlines() if line.startswith("error: unsupported Rustle autodiff:")])
            raise SystemExit(f"Autodiff compilation failed at level {opt}")
        if subprocess.run([exe], cwd=directory, env=env, capture_output=True).returncode:
            raise SystemExit(f"Unexpected autodiff output at level {opt}")
        symbols = subprocess.check_output(["readelf", "-Ws", exe], text=True).lower()
        if "enzyme" in symbols or "llvm." in symbols:
            raise SystemExit("Unexpected external autodiff implementation")

    for source, flags, diagnostic in (
        (BRANCH, [enable], "expected straight-line arithmetic"),
        (REVERSE, [enable], "expected width-one forward mode"),
        (POSITIVE, [], "does not support the autodiff intrinsic"),
        ("fn main() {}", [enable, enable], "-Zautodiff is not supported"),
        ("fn main() {}", [enable + ",PrintSteps"], "-Zautodiff is not supported"),
        ("fn main() {}", ["-Zautodiff-post-passes=sroa"], "-Zautodiff-post-passes is not supported"),
    ):
        result = subprocess.run([*cmd, *flags, "-Zmir-opt-level=0", "--emit=obj", "-"],
                                env=env, cwd=directory, text=True, input=source, capture_output=True)
        if (not result.returncode or diagnostic not in result.stderr
                or "internal compiler error" in result.stderr):
            raise SystemExit(f"Expected {diagnostic!r} for {flags}")
