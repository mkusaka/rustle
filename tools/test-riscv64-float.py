"""Check RV64 FP exhaustion and quad alignment with mixed Rust and C ABI calls."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

LIB = """#![feature(f16, f128, rust_preserve_none_cc)]
#[inline(never)]
pub extern "C" fn half(a: f16, tail: u64) -> f16 {
    f16::from_bits(a.to_bits() ^ tail as u16)
}
#[inline(never)]
pub extern "C" fn quad(a: f128, tail: u64) -> f128 {
    f128::from_bits(a.to_bits() ^ tail as u128)
}
#[inline(never)]
pub extern "C" fn mixed(a: f16, b: f128, c: f64, d: f32, tail: u64) -> u128 {
    a.to_bits() as u128 ^ b.to_bits() ^ c.to_bits() as u128 ^ d.to_bits() as u128 ^ tail as u128
}
#[repr(C)]
pub struct Spill(pub [u64; 11]);

#[inline(never)]
pub extern "C" fn far_quad(
    _a: u64,
    _b: u64,
    _c: u64,
    _d: u64,
    _e: u64,
    _f: u64,
    _g: u64,
    _h: u64,
    before: u64,
    value: f128,
    after: u64,
) -> u128 {
    value.to_bits() ^ ((before as u128) << 64) ^ after as u128
}

#[inline(never)]
pub unsafe extern "C" fn variable(half: f16, quad: f128, mut ap: ...) -> u128 {
    let (a, b) = unsafe { (ap.next_arg::<u64>(), ap.next_arg::<u64>()) };
    quad.to_bits() ^ ((a as u128) << 64) ^ b as u128 ^ half.to_bits() as u128
}

// The hidden result pointer also consumes an integer argument register.
macro_rules! spill_case {
    ($name:ident, $ty:ty, $abi:literal) => {
        #[inline(never)]
        pub extern $abi fn $name(
            a: $ty,
            b: $ty,
            c: $ty,
            d: $ty,
            e: $ty,
            f: $ty,
            g: $ty,
            h: $ty,
            i: $ty,
            j: $ty,
            tail: u64,
        ) -> Spill {
            let values = [a, b, c, d, e, f, g, h, i, j];
            Spill(std::array::from_fn(|k| {
                if k == 10 {
                    tail
                } else {
                    values[k].to_bits() as u64
                }
            }))
        }
    };
}
spill_case!(spill, f16, "C");
spill_case!(half_rust, f16, "Rust");
spill_case!(single_rust, f32, "Rust");
spill_case!(double_rust, f64, "Rust");
spill_case!(half_none, f16, "rust-preserve-none");
spill_case!(single_none, f32, "rust-preserve-none");
spill_case!(double_none, f64, "rust-preserve-none");
"""

MAIN = """#![feature(f16, f128)]
use float_abi::*;
use std::hint::black_box;
fn main() {
    for i in 0..=255u64 {
        let x = black_box(i.wrapping_mul(0x9e3779b97f4a7c15));
        let y = x as u128 | ((!x as u128) << 64);
        let a = f16::from_bits(x as u16);
        let b = f128::from_bits(y);
        let c = f64::from_bits(x);
        let d = f32::from_bits(x as u32);
        let tag = black_box(0x6162636465666768u64);
        assert_eq!(half(a, tag).to_bits(), x as u16 ^ tag as u16, "half");
        assert_eq!(quad(b, tag).to_bits(), y ^ tag as u128, "quad");
        assert_eq!(
            mixed(a, b, c, d, tag),
            a.to_bits() as u128 ^ y ^ x as u128 ^ d.to_bits() as u128 ^ tag as u128,
            "mixed"
        );
        assert_eq!(
            far_quad(1, 2, 3, 4, 5, 6, 7, 8, tag, b, x),
            y ^ ((tag as u128) << 64) ^ x as u128,
            "far_quad"
        );
        assert_eq!(
            unsafe { variable(a, b, tag, x) },
            y ^ ((tag as u128) << 64) ^ x as u128 ^ a.to_bits() as u128,
            "variable"
        );
        macro_rules! check {
            ($name:ident, $ty:ty, $bits:ty) => {{
                let r = |j: $bits| <$ty>::from_bits((x as $bits).wrapping_add(j));
                assert_eq!(
                    $name(
                        r(0),
                        r(1),
                        r(2),
                        r(3),
                        r(4),
                        r(5),
                        r(6),
                        r(7),
                        r(8),
                        r(9),
                        tag
                    )
                    .0,
                    std::array::from_fn(|k| if k == 10 {
                        tag
                    } else {
                        r(k as $bits).to_bits() as u64
                    }),
                    stringify!($name)
                );
            }};
        }
        check!(spill, f16, u16);
        check!(half_rust, f16, u16);
        check!(single_rust, f32, u32);
        check!(double_rust, f64, u64);
        check!(half_none, f16, u16);
        check!(single_none, f32, u32);
        check!(double_none, f64, u64);
    }
}
"""


def main(compiler, plugin):
    triple = "riscv64gc-unknown-linux-gnu"
    native = f"host: {triple}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = [] if native else ["qemu-riscv64", "-L", prefix]
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    flags = [compiler, "--target", triple, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    backends = {"stock": "llvm", "rustle": plugin}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "float_abi.rs").write_text(LIB)
        Path(tmp, "main.rs").write_text(MAIN)
        for level in (0, 3):
            for label, producer in backends.items():
                rlib = f"libfloat_abi_{label}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", "float_abi.rs", "-o", rlib], check=True, **opts)
                for caller, backend in backends.items():
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    "--extern", f"float_abi={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                    subprocess.run([*runner, "./probe"], check=True, **opts)
                    print(f"RV64 FP ABI O{level}: {caller} caller, {label} library passed", flush=True)


if __name__ == "__main__":
    main(*(Path(a).resolve(strict=True) for a in sys.argv[1:]))
