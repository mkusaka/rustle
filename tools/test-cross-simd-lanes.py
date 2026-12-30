"""Check integer, floating-point and pointer SIMD argument and result locations across Rust crate boundaries."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

FLOAT_CASES = [
    (f"flip{width}x{lanes}", f"f{width}", f"u{width}", lanes)
    for width in (16, 32, 64)
    for lanes in range(1, 6)
]

LIB = """#![feature(portable_simd, f16)]
use std::hint::black_box;
use std::simd::Simd;

macro_rules! lanes {
    ($f:ident, $t:ty) => {
        #[inline(never)]
        pub fn $f(a: Simd<$t,1>) -> Simd<$t,1> { !a }
    };
}
lanes!(v8,u8);
lanes!(v16,u16);
lanes!(v32,u32);
lanes!(v64,u64);
lanes!(signed8,i8);
lanes!(signed16,i16);
lanes!(signed32,i32);
lanes!(signed64,i64);
lanes!(signed_size,isize);
lanes!(unsigned_size,usize);

macro_rules! narrow {
    ($f:ident, $t:ty, $n:literal) => {
        #[inline(never)]
        pub fn $f(a: Simd<$t, $n>) -> Simd<$t, $n> { !a.reverse() }
    };
}
narrow!(u8x2, u8, 2);
narrow!(u8x4, u8, 4);
narrow!(u16x2, u16, 2);
narrow!(i8x2, i8, 2);
narrow!(i8x4, i8, 4);
narrow!(i16x2, i16, 2);
narrow!(u8x3, u8, 3);
narrow!(u8x5, u8, 5);
narrow!(u16x3, u16, 3);
narrow!(u8x8, u8, 8);
narrow!(u16x4, u16, 4);
narrow!(u32x2, u32, 2);
narrow!(i8x3, i8, 3);
narrow!(i8x5, i8, 5);
narrow!(i16x3, i16, 3);
narrow!(i8x8, i8, 8);
narrow!(i16x4, i16, 4);
narrow!(i32x2, i32, 2);

macro_rules! flip {
    ($f:ident, $t:ty, $n:literal) => {
        #[inline(never)]
        pub fn $f(a: Simd<$t, $n>) -> Simd<$t, $n> { -a.reverse() }
    };
}
""" + "".join(f"flip!({f}, {t}, {n});\n" for f, t, _, n in FLOAT_CASES) + """
#[inline(never)]
pub fn float_spill(
    _: f64, _: f64, _: f64, _: f64, _: f64, _: f64, _: f64, _: f64,
    a: Simd<f16, 1>, b: Simd<f16, 2>, c: Simd<f32, 1>, d: Simd<f64, 1>,
) -> [u64; 5] {
    [a[0].to_bits() as u64, b[0].to_bits() as u64, b[1].to_bits() as u64,
     c[0].to_bits() as u64, d[0].to_bits()]
}

#[inline(never)]
pub fn second(_: Simd<*const u32, 1>, b: Simd<*const u32, 1>) -> Simd<*const u32, 1> { b }

#[inline(never)]
pub fn second_mut(_: Simd<*mut u32, 1>, b: Simd<*mut u32, 1>) -> Simd<*mut u32, 1> { b }

#[inline(never)]
pub fn swap_pair(a: Simd<*const u32, 2>) -> Simd<*const u32, 2> { a.reverse() }

// Mix integer, floating-point and vector arguments across the AAPCS64 FP register limit.
#[inline(never)]
pub fn spill(
    a: Simd<u8, 1>, b: Simd<u16, 1>, tag: u64, c: Simd<u32, 1>, d: Simd<u64, 1>,
    e: f64, f: Simd<i8, 1>, g: Simd<i32, 1>, h: Simd<i16, 1>, i: Simd<u8, 1>,
    j: Simd<u16, 1>, k: Simd<u32, 1>, l: Simd<u64, 1>, tail: u64,
    m: Simd<u8, 2>, n: Simd<u8, 4>, o: Simd<u16, 2>,
) -> [u64; 22] {
    black_box([
        a[0] as u64, b[0] as u64, tag, c[0] as u64, d[0], e.to_bits(),
        f[0] as u64, g[0] as u64, h[0] as u64, i[0] as u64, j[0] as u64,
        k[0] as u64, l[0], tail, m[0] as u64, m[1] as u64,
        n[0] as u64, n[1] as u64, n[2] as u64, n[3] as u64, o[0] as u64, o[1] as u64,
    ])
}
"""

MAIN = """#![feature(portable_simd, f16)]
use std::hint::black_box;
use std::simd::Simd;
use lanes::*;

fn main() {
    let mut values = black_box([1u32, 2]);
    let a = std::ptr::from_ref(&values[0]);
    let b = std::ptr::from_ref(&values[1]);
    let x = black_box(Simd::splat(a));
    let y = black_box(Simd::splat(b));
    assert!(second(x, y)[0] == b, "const pointer lane");
    let pair = swap_pair(Simd::from_array([a, b]));
    assert!(pair[0] == b && pair[1] == a, "pointer pair");
    let a = std::ptr::from_mut(&mut values[0]);
    let b = std::ptr::from_mut(&mut values[1]);
    assert!(second_mut(Simd::splat(a), Simd::splat(b))[0] == b, "mut pointer lane");

    for i in 0..=255u64 {
        let x = black_box(i.wrapping_mul(0x9e3779b97f4a7c15));
        macro_rules! check {
            ($f:ident, $t:ty) => {{
                let a = Simd::<$t, 1>::splat(x as $t);
                assert_eq!($f(a)[0], !(x as $t), stringify!($f));
                assert_eq!(black_box($f as fn(Simd<$t,1>) -> Simd<$t,1>)(a)[0], !(x as $t), stringify!($f));
            }};
        }
        check!(v8, u8);
        check!(v16, u16);
        check!(v32, u32);
        check!(v64, u64);
        check!(signed8, i8);
        check!(signed16, i16);
        check!(signed32, i32);
        check!(signed64, i64);
        check!(signed_size, isize);
        check!(unsigned_size, usize);
        macro_rules! multi {
            ($f:ident, $t:ty, $n:literal) => {{
                type V = Simd<$t, $n>;
                let raw = std::array::from_fn(|k| x.rotate_left(17 * k as u32) as $t);
                let a = V::from_array(raw);
                // Both crates can share a single SIMD helper at link time.
                // Compute the reference with scalar operations on the original array.
                let mut expected = raw.map(|v| !v);
                expected.reverse();
                assert_eq!($f(a).to_array(), expected, stringify!($f));
                let indirect = black_box($f as fn(V) -> V)(a);
                assert_eq!(indirect.to_array(), expected, stringify!($f));
            }};
        }
        multi!(u8x2, u8, 2);
        multi!(u8x4, u8, 4);
        multi!(u16x2, u16, 2);
        multi!(i8x2, i8, 2);
        multi!(i8x4, i8, 4);
        multi!(i16x2, i16, 2);
        multi!(u8x3, u8, 3);
        multi!(u8x5, u8, 5);
        multi!(u16x3, u16, 3);
        multi!(u8x8, u8, 8);
        multi!(u16x4, u16, 4);
        multi!(u32x2, u32, 2);
        multi!(i8x3, i8, 3);
        multi!(i8x5, i8, 5);
        multi!(i16x3, i16, 3);
        multi!(i8x8, i8, 8);
        multi!(i16x4, i16, 4);
        multi!(i32x2, i32, 2);
        macro_rules! float {
            ($f:ident, $t:ty, $u:ty, $n:literal) => {{
                type V = Simd<$t, $n>;
                // Include signaling NaNs and both zero signs. Compare payload bits directly.
                let bits: [$u; $n] = std::array::from_fn(|k| match i {
                    1 => <$t>::INFINITY.to_bits() | (k as $u + 1),
                    2 => (-0.0 as $t).to_bits(),
                    _ => x.rotate_left(19 * k as u32) as $u,
                });
                let a = V::from_array(bits.map(<$t>::from_bits));
                let mut expected = bits.map(|v| v ^ (1 << (<$u>::BITS - 1)));
                expected.reverse();
                let actual = $f(a).to_array().map(<$t>::to_bits);
                assert_eq!(actual, expected, stringify!($f));
                let indirect = black_box($f as fn(V) -> V)(a);
                assert_eq!(indirect.to_array().map(<$t>::to_bits), expected, stringify!($f));
            }};
        }
""" + "".join(f"        float!({f}, {t}, {u}, {n});\n" for f, t, u, n in FLOAT_CASES) + """
        let [a, b, c] = [x as u16, (x >> 16) as u16, (x >> 32) as u16];
        let d = x as u32;
        let got = float_spill(
            1., 2., 3., 4., 5., 6., 7., 8.,
            Simd::splat(f16::from_bits(a)), Simd::from_array([b, c].map(f16::from_bits)),
            Simd::splat(f32::from_bits(d)), Simd::splat(f64::from_bits(x)),
        );
        assert_eq!(got, [a as u64, b as u64, c as u64, d as u64, x]);
        let mut expected: [u64; 22] = std::array::from_fn(|j| x.rotate_left(j as u32) ^ j as u64);
        macro_rules! lane {
            ($i:literal, $t:ty) => {{
                let v = expected[$i] as $t;
                expected[$i] = v as u64;
                Simd::splat(v)
            }};
        }
        for value in &mut expected[14..20] { *value &= 0xff; }
        for value in &mut expected[20..] { *value &= 0xffff; }
        let actual = spill(
            lane!(0,u8), lane!(1,u16), expected[2], lane!(3,u32), lane!(4,u64),
            f64::from_bits(expected[5]), lane!(6,i8), lane!(7,i32), lane!(8,i16),
            lane!(9,u8), lane!(10,u16), lane!(11,u32), lane!(12,u64), expected[13],
            Simd::from_array(std::array::from_fn(|k| expected[14 + k] as u8)),
            Simd::from_array(std::array::from_fn(|k| expected[16 + k] as u8)),
            Simd::from_array(std::array::from_fn(|k| expected[20 + k] as u16)),
        );
        assert_eq!(actual, expected);
    }
}
"""


TARGETS = {
    "aarch64-unknown-linux-gnu": "aarch64",
    "aarch64-unknown-linux-musl": "aarch64",
    "riscv64gc-unknown-linux-gnu": "riscv64",
    "riscv64gc-unknown-linux-musl": "riscv64",
}


def main(compiler, plugin, target):
    arch = TARGETS[target]
    musl = target.endswith("-musl")
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60).splitlines()
    native = f"host: {target}" in report or (musl and f"host: {target.removesuffix('-musl')}-gnu" in report)
    prefix = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    runner = [] if native else [f"qemu-{arch}", "-L", prefix]
    gcc = "gcc" if native else f"{arch}-linux-gnu-gcc"
    flags = [compiler, "--target", target, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    if musl:
        flags.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
        runner = [] if native else [f"qemu-{arch}"]
    backends = {"stock": "llvm", "rustle": plugin}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "lanes.rs").write_text(LIB)
        Path(tmp, "main.rs").write_text(MAIN)
        for level in (0, 3):
            for label, producer in backends.items():
                rlib = f"liblanes_{label}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", "lanes.rs", "-o", rlib], check=True, **opts)
                for caller, backend in backends.items():
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    "--extern", f"lanes={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                    if musl and b"INTERP" in subprocess.check_output(["readelf", "-lW", "probe"], **opts):
                        raise SystemExit("expected a statically linked musl executable")
                    subprocess.run([*runner, "./probe"], check=True, **opts)
                    print(f"{target} Rust SIMD O{level}: {caller} caller, {label} library passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=TARGETS, default="aarch64-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)
