"""Exercise AArch64 and RV64 retag hooks, OpenMP launches and autodiff on GNU/Linux."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![feature(autodiff)]
#![allow(incomplete_features)]
use core::autodiff::{autodiff_forward, autodiff_reverse};
use core::hint::black_box;

#[autodiff_forward(dsquare, Dual, Dual)]
fn square(x: f64) -> f64 { x*x }

#[autodiff_forward(dproduct, 2, Dual, Dual, Dual)]
fn product(x: f32, y: f32) -> f32 { x*y }

#[autodiff_reverse(dmix, Active, Active, Active)]
fn mix(x: f64, y: f64) -> f64 { x*y + x }

#[autodiff_reverse(dsum, Duplicated, Active)]
fn sum(x: &[f32; 3]) -> f32 { x[0]*x[0] + x[1]*x[1] + x[2]*x[2] }

fn main() {
    assert_eq!(dsquare(black_box(3.), 2.), (9., 12.));
    assert_eq!(dproduct(black_box(3.), 1., 0., 4., 0., 1.), [12., 4., 3.]);
    assert_eq!(dmix(black_box(2.), 3., 4.), (8., 16., 8.));
    let mut grad = [3., 2., 1.];
    assert_eq!(dsum(&black_box([1., 2., 3.]), &mut grad, 2.), 14.);
    assert_eq!(grad, [7., 10., 13.]);
}
"""


def main(compiler, backend, arch="aarch64"):
    marker = "rv64" if arch == "riscv64" else arch
    target = "riscv64gc-unknown-linux-gnu" if arch == "riscv64" else "aarch64-unknown-linux-gnu"
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    for script in ("test-retag.py", "test-offload-query.py"):
        subprocess.run([sys.executable, Path(__file__).with_name(script),
                        compiler, backend, target], env=env, check=True)
    report = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "-vV"],
                                     env=env, text=True, timeout=120)
    for feature in ("retag", "offload", "autodiff"):
        if f"(rustle-{marker}-{feature}-v1)" not in report.split():
            raise SystemExit(f"Missing {arch} {feature} marker")
    runner, linker = [], "gcc"
    if f"host: {target}" not in report:
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
        linker = f"{arch}-linux-gnu-gcc"
    with tempfile.TemporaryDirectory() as tmp:
        # The optional launch and hook ABIs have not been enabled for COFF.
        for flag, message in (
            ("-Zcodegen-emit-retag", "retag hooks require"),
            ("-Zautodiff=Enable", "-Zautodiff is not supported"),
            ("-Zoffload=Test", "-Zoffload is not supported"),
        ):
            bad = subprocess.run([compiler, f"-Zcodegen-backend={backend}",
                                  "--target=aarch64-pc-windows-msvc", "-Zunstable-options",
                                  "-Csymbol-mangling-version=v0", flag, "--crate-type=lib",
                                  "--emit=obj=bad.o", "-"],
                                 cwd=tmp, env=env, text=True, input="#![feature(no_core)]\n#![no_core]\n",
                                 capture_output=True, timeout=120)
            if (bad.returncode != 1 or message not in bad.stderr
                    or (Path(tmp) / "bad.o").exists() or "internal compiler error" in bad.stderr):
                raise SystemExit(f"Missing unsupported-target diagnostic for {flag}")
        for opt, modifiers in (("0", ""), ("3", ",NoTT,NoPostopt")):
            subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                            "--target=" + target, "-Ccodegen-units=1", "-Cpanic=abort",
                            "-Clinker=" + linker, "-Clink-arg=-fuse-ld=bfd", "-Copt-level=" + opt,
                            "-Zautodiff=Enable" + modifiers, "-o", "autodiff", "-"],
                           env=env, cwd=tmp, text=True, input=SOURCE, timeout=120, check=True)
            subprocess.run([*runner, "./autodiff"], env=env, cwd=tmp, timeout=60, check=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
