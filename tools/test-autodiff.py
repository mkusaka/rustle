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

#[autodiff_forward(dscale, Dual, Const, Dual)]
fn scale(x: f64, factor: f64) -> f64 { x*factor }

// A user's function with a math intrinsic's name must retain its own meaning.
#[inline(never)]
fn sin(x: f64) -> f64 { x * x + 1. }

#[inline(never)]
fn helper(x: f64, y: f64) -> f64 { sin(x) * y }

#[autodiff_forward(dchain, Dual, Dual, Dual)]
fn chain(x: f64, y: f64) -> f64 { helper(x, y) + sin(y) }

#[autodiff_forward(dmath, Dual, Dual)]
fn math(x: f64) -> f64 { x.exp().ln() + x.sin() + x.cos() + (x + 4.).sqrt() }

#[autodiff_forward(dwave, Dual, DualOnly)]
fn wave(x: f32) -> f32 { x.cos() }

#[autodiff_reverse(rchain, Active, Active, Active)]
fn reverse_chain(x: f64, y: f64) -> f64 { helper(x, y) + sin(y) }

#[autodiff_reverse(rloss, Active, Const, Active, ActiveOnly)]
fn loss(x: f32, scale: f32, y: f32) -> f32 { scale*x/y }

#[autodiff_reverse(rlog, Active, ActiveOnly)]
fn log_sqrt(x: f64) -> f64 { (x + 4.).sqrt().ln() }

#[autodiff_reverse(runused, Active, Active, Active)]
fn unused(x: f32, _y: f32) -> f32 { x }

fn main() {
    // The inactive operand has no tangent, even with nonfinite primals.
    let (p, d) = dscale(black_box(f64::INFINITY), 2., 0.5);
    assert_eq!((p, d), (f64::INFINITY, 1.));
    let (p, d) = dscale(black_box(f64::NAN), 1., -2.);
    assert!(p.is_nan());
    assert_eq!(d, -2.);
    let (p, d) = dscale(black_box(0.), 0., -2.);
    assert_eq!(p.to_bits(), (-0.0f64).to_bits());
    assert_eq!(d.to_bits(), (-0.0f64).to_bits());
    assert_eq!(rchain(black_box(2.), 4., -2.), (37., -32., -26.));
    assert_eq!(rloss(black_box(6.), 4., 2., 0.5), (1., -3.));
    assert_eq!(rlog(black_box(0.), 4.), (0.5,));
    assert_eq!(runused(black_box(1.), 2., 3.), (1., 3., 0.));
    assert_eq!(dchain(black_box(2.), 3., 4., 1.), (37., 61.));
    assert_eq!(dmath(black_box(0.), 4.), (3., 9.));
    assert!((dwave(black_box(1.), 2.) + 1.6829419).abs() < 1e-6);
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
RECURSIVE = HEADER + """
#[inline(never)]
#[allow(unconditional_recursion)]
fn recurse(x: f64) -> f64 { recurse(x + 1.) }
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { recurse(x) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""
MIXED = HEADER + """
#[autodiff_forward(df, Dual, Const, Dual)]
fn f(x: f64, n: i32) -> f64 { x * n as f64 }
fn main() { black_box(df(black_box(2.), 1., 3)); }
"""
WIDE = HEADER + """
#[autodiff_forward(df, 2, Dual, Dual)]
fn f(x: f64) -> f64 { x*x }
fn main() { black_box(df(black_box(2.), 1., 2.)); }
"""
DYNAMIC = "#![feature(core_intrinsics)]\n#![allow(internal_features)]\n" + HEADER + """
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { x*x }
fn other(x: f64) -> f64 { -x }
#[inline(never)]
fn change(p: &mut fn(f64) -> f64) { *p = other; }
fn main() {
    let mut p: fn(f64) -> f64 = f;
    change(&mut p);
    let result: (f64, f64) = core::intrinsics::autodiff(p, df, (2.0f64, 1.0f64));
    black_box(result);
}
"""
NO_ACTIVE = HEADER + """
#[autodiff_reverse(df, Const, Active)]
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
        (RECURSIVE, [enable], "recursive calls"),
        (WIDE, [enable], "expected width-one scalar activities"),
        (MIXED, [enable], "expected matching scalar f32 or f64 inputs and result"),
        (DYNAMIC, [enable], "expected a known primal function"),
        (NO_ACTIVE, [enable], "reverse mode requires an Active input"),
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
