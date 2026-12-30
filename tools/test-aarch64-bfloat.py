"""Check bfloat16 payloads, widening, and AAPCS64 homogeneous record returns."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

LIB = """#![feature(f16b, f16, f128, portable_simd)]
use core::simd::Simd;
use core::num::f16b;
use std::hint::black_box;

#[repr(C)]
pub struct Triple(pub f16b, pub f16b, pub f16b);

// Keep each definition in the library so that the independently
// compiled caller must consume all the returned FP registers.
#[repr(C)]
pub struct Record<T, const N: usize>(pub [T; N]);
macro_rules! returns {
    ($ty:ty, $two:ident, $three:ident, $four:ident) => {
        #[inline(never)]
        pub extern "C" fn $two(_: $ty, _: $ty, c: $ty, d: $ty) -> Record<$ty, 2> {
            Record([d, c])
        }
        #[inline(never)]
        pub extern "C" fn $three(_: $ty, b: $ty, c: $ty, d: $ty) -> Record<$ty, 3> {
            Record([d, c, b])
        }
        #[inline(never)]
        pub extern "C" fn $four(a: $ty, b: $ty, c: $ty, d: $ty) -> Record<$ty, 4> {
            Record([d, c, b, a])
        }
    };
}
returns!(f16, h2, h3, h4);
returns!(f16b, b2, b3, b4);
returns!(f32, s2, s3, s4);
returns!(f64, d2, d3, d4);
returns!(f128, q2, q3, q4);
returns!(Simd<u32, 2>, v2, v3, v4);
returns!(Simd<u32, 4>, w2, w3, w4);

#[inline(never)]
pub fn identity(value: f16b) -> f16b { black_box(value) }

#[inline(never)]
pub extern "C" fn rotate(input: Triple) -> Triple {
    Triple(input.1, input.2, input.0)
}

// The first eight arguments use FP registers. The last one crosses
// the register boundary, and the triple is returned in FP registers.
#[inline(never)]
pub extern "C" fn pick(
    first: f16b, b: f16b, c: f16b, d: f16b, e: f16b,
    f: f16b, g: f16b, eighth: f16b, ninth: f16b,
) -> Triple {
    black_box([b, c, d, e, f, g]);
    Triple(ninth, first, eighth)
}
"""

MAIN = """#![feature(f16b, f16, f128, portable_simd)]
use core::simd::Simd;
use bf::{identity, pick, rotate, Triple};
use core::num::f16b;
use std::hint::black_box;

fn main() {
    macro_rules! check {
        ($values:expr, $bits:expr, $two:ident, $three:ident, $four:ident) => {{
            let [a, b, c, d] = black_box($values);
            assert_eq!(bf::$two(a, b, c, d).0.map($bits), [d, c].map($bits));
            assert_eq!(bf::$three(a, b, c, d).0.map($bits), [d, c, b].map($bits));
            assert_eq!(bf::$four(a, b, c, d).0.map($bits), [d, c, b, a].map($bits));
        }};
    }
    fn lanes<const N: usize>(bits: u128) -> Simd<u32, N> {
        Simd::from_array(std::array::from_fn(|i| (bits >> (32 * i)) as u32))
    }
    for seed in 0..128u128 {
        let bits: [u128; 4] = std::array::from_fn(|i| {
            let n = seed * 4 + i as u128;
            0x7fff8000000000007ff800007fc07e11 ^ n.wrapping_mul(0xda942042e4dd58b55851f42d4c957f2d)
        });
        check!(bits.map(|v| f16::from_bits(v as u16)), f16::to_bits, h2, h3, h4);
        check!(bits.map(|v| f16b::from_bits(v as u16)), f16b::to_bits, b2, b3, b4);
        check!(bits.map(|v| f32::from_bits(v as u32)), f32::to_bits, s2, s3, s4);
        check!(bits.map(|v| f64::from_bits(v as u64)), f64::to_bits, d2, d3, d4);
        check!(bits.map(f128::from_bits), f128::to_bits, q2, q3, q4);
        check!(bits.map(lanes::<2>), Simd::<u32, 2>::to_array, v2, v3, v4);
        check!(bits.map(lanes::<4>), Simd::<u32, 4>::to_array, w2, w3, w4);
    }

    assert_eq!(core::mem::size_of::<Triple>(), 6);
    for bits in 0..=u16::MAX {
        let x = identity(f16b::from_bits(black_box(bits)));
        assert_eq!(x.to_bits(), bits);
        let wide = f32::from_bits(u32::from(bits) << 16);
        assert_eq!(f32::from(x).to_bits(), wide.to_bits());
        assert_eq!(x.partial_cmp(&f16b::default()), wide.partial_cmp(&0.0));

        let y = f16b::from_bits(!bits);
        let z = f16b::from_bits(bits.rotate_left(5));
        let zero = f16b::default();
        let Triple(a, b, c) = rotate(pick(x, zero, zero, zero, zero, zero, zero, y, z));
        assert_eq!([a.to_bits(), b.to_bits(), c.to_bits()], [bits, !bits, bits.rotate_left(5)]);
    }
}
"""


def main(compiler, plugin, triple):
    musl = triple.endswith("-musl")
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60).splitlines()
    native = f"host: {triple}" in report or (musl and "host: aarch64-unknown-linux-gnu" in report)
    prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-L", prefix]
    gcc = "gcc" if native else "aarch64-linux-gnu-gcc"
    flags = [compiler, "--target", triple, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    if musl:
        flags.append("-Clink-self-contained=yes")
        runner = [] if native else ["qemu-aarch64"]
    backends = {"stock": "llvm", "rustle": plugin}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "bf.rs").write_text(LIB)
        Path(tmp, "main.rs").write_text(MAIN)
        for backend in backends.values():
            cfg = subprocess.check_output([*flags, f"-Zcodegen-backend={backend}", "--print=cfg"],
                                          text=True, **opts)
            if "target_has_reliable_f16b" not in cfg.splitlines():
                raise SystemExit(f"Missing AArch64 bfloat16 support in {backend}")
        for level in (0, 3):
            for label, producer in backends.items():
                rlib = f"libbf_{label}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", "bf.rs", "-o", rlib], check=True, **opts)
                for caller, backend in backends.items():
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    "--extern", f"bf={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                    if musl and b"INTERP" in subprocess.check_output(["readelf", "-lW", "probe"], **opts):
                        raise SystemExit("expected a statically linked musl executable")
                    subprocess.run([*runner, "./probe"], check=True, **opts)
                    print(f"{triple} bfloat16 and record returns O{level}: {caller} caller, {label} library passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl"),
                        default="aarch64-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)
