"""Exercise forward and reverse derivatives on static AArch64 and RV64 musl."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![feature(autodiff)]
#![allow(incomplete_features)]
use core::autodiff::*;
use core::hint::black_box;

#[autodiff_forward(jacobian, 2, Dual, Dual, Dual)]
#[autodiff_reverse(gradient, Active, Active, Active)]
fn branch(x: f64, y: f64) -> f64 {
    if x < y { x*x + x*y } else { y*y - x*y }
}

#[autodiff_forward(derivative, Dual, Dual)]
#[autodiff_reverse(backward, Active, Active)]
fn cube(x: f32) -> f32 { x*x*x }

fn main() {
    for x in -8..=8 {
        let x = black_box(x as f64);
        for y in -8..=8 {
            let y = black_box(y as f64);
            let (dx, dy) = if x < y { (2.*x+y, x) } else { (-y, 2.*y-x) };
            let value = branch(x, y);
            assert_eq!(jacobian(x, 1., 0., y, 0., 1.), [value, dx, dy]);
            assert_eq!(gradient(x, y, -2.), (value, -2.*dx, -2.*dy));
        }
        let x = x as f32;
        assert_eq!(derivative(x, 0.5), (cube(x), 1.5*x*x));
        assert_eq!(backward(x, 2.), (cube(x), 6.*x*x));
    }
}
"""


def main(compiler, plugin):
    version = subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    for arch, triple in (("aarch64", "aarch64"), ("riscv64", "riscv64gc")):
        target = f"{triple}-unknown-linux-musl"
        native = f"host: {triple}-unknown-linux-" in version
        linker = "gcc" if native else f"{arch}-linux-gnu-gcc"
        runner = [] if native else [f"qemu-{arch}"]
        with tempfile.TemporaryDirectory() as tmp:
            opts = dict(cwd=tmp, timeout=180, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
            Path(tmp, "ad.rs").write_text(SOURCE)
            for level in (0, 3):
                probe = f"ad{level}"
                obj = probe + ".o"
                subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target", target,
                                "--edition=2024", "-Zautodiff=Enable", "-Clink-self-contained=yes",
                                "-Ctarget-feature=+crt-static", f"-Clinker={linker}", "-Clink-arg=-fuse-ld=bfd",
                                "-Ccodegen-units=1", f"-Copt-level={level}", f"--emit=obj={obj},link={probe}",
                                "ad.rs"], check=True, **opts)
                if b"INTERP" in subprocess.check_output(["readelf", "-lW", probe], **opts):
                    raise AssertionError("Expected static musl linkage")
                elf = subprocess.check_output(["readelf", "-WSs", obj], **opts).lower()
                if any(name in elf for name in (b".llvmbc", b".llvm.lto", b"enzyme", b" llvm.")):
                    raise AssertionError("Unexpected LLVM or Enzyme artifact in derivative object")
                subprocess.run([*runner, "./" + probe], check=True, **opts)
                print(f"{target} O{level} forward and reverse derivatives passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
