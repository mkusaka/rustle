//! Compare exact fractions and exponents, including the subnormal boundaries.
#![feature(f16, f128, link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::mem::transmute;

#[repr(simd)]
#[derive(Copy, Clone)]
struct Pair<T>([T; 2]);

macro_rules! check {
    ($f:ident, $u:ident, $bias:expr, $frac:expr) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.frexp.", stringify!($f), ".i32")]
            fn scalar(x: $f) -> ($f, i32);
            #[link_name = concat!("llvm.frexp.v2", stringify!($f), ".v2i32")]
            fn vector(x: Pair<$f>) -> (Pair<$f>, Pair<i32>);
        }
        let half = (0.5 as $f).to_bits();
        let unit = 1 as $u;
        let sign = unit << ($u::BITS - 1);
        let normal = unit << $frac;
        let inf = $f::INFINITY.to_bits();
        let nan = inf | (normal >> 1) | 5;
        // LLVM's intrinsic ABI cannot return extra tuple padding fields.
        // Keep unequal vector widths on the Rustle path.
        let validate = |bits: $u, expected: $u, power: i32| {
            let input = [$f::from_bits(bits), $f::from_bits(bits | sign)];
            let vector_result = if cfg!(rustle_wide) || $frac == 23 {
                let (v, n) = unsafe { vector(black_box(Pair(input))) };
                Some(unsafe { (transmute::<_, [$u; 2]>(v), transmute::<_, [i32; 2]>(n)) })
            } else {
                None
            };
            for (i, x) in input.into_iter().enumerate() {
                let (m, e) = unsafe { scalar(black_box(x)) };
                // Some targets canonicalize NaNs during the reference call.
                if bits > inf && !cfg!(rustle_wide) {
                    assert!(m.is_nan());
                    if let Some((values, _)) = vector_result {
                        assert!($f::from_bits(values[i]).is_nan());
                    }
                    continue;
                }
                let want = expected | (x.to_bits() & sign);
                assert_eq!(m.to_bits(), want);
                if bits < inf {
                    assert_eq!(e, power);
                }
                if let Some((values, powers)) = vector_result {
                    assert_eq!(values[i], want);
                    if bits < inf {
                        assert_eq!(powers[i], power);
                    }
                }
            }
        };
        if cfg!(rustle_wide) || $frac == 23 {
            let x = Pair([$f::from_bits(1), -3.0 as $f]);
            let (v, n) = unsafe { vector(black_box(x)) };
            assert_eq!(
                unsafe { transmute::<_, [$u; 2]>(v) },
                [half, (-0.75 as $f).to_bits()]
            );
            assert_eq!(
                unsafe { transmute::<_, [i32; 2]>(n) },
                [2 - $bias - $frac, 2]
            );
        }
        validate(0, 0, 0);
        validate(1, half, 2 - $bias - $frac);
        validate(3, half | (normal >> 1), 3 - $bias - $frac);
        validate(normal - 1, half + normal - 2, 1 - $bias);
        validate(normal, half, 2 - $bias);
        validate((3.0 as $f).to_bits(), (0.75 as $f).to_bits(), 2);
        validate(inf - 1, half + normal - 1, $bias + 1);
        validate(inf, inf, 0);
        validate(nan, nan, 0);
    }};
}

// A binary32 power of two is exact throughout the finite binary16 range.
// Reconstruct each input independently of the backend's normalization code.
fn all_finite_half() {
    unsafe extern "llvm-intrinsic" {
        #[link_name = "llvm.frexp.f16.i32"]
        fn split(x: f16) -> (f16, i32);
    }
    for bits in 0..=u16::MAX {
        let x = f16::from_bits(bits);
        if !x.is_finite() {
            continue;
        }
        let (fraction, exponent) = unsafe { split(black_box(x)) };
        let magnitude = fraction.to_bits() & 0x7fff;
        if bits & 0x7fff == 0 {
            assert_eq!((fraction.to_bits(), exponent), (bits, 0));
        } else {
            assert!((0x3800..0x3c00).contains(&magnitude));
            assert!((-23..=16).contains(&exponent));
            let scale = f32::from_bits(((127 + exponent) as u32) << 23);
            assert_eq!(fraction as f32 * scale, x as f32);
        }
    }
}

fn main() {
    all_finite_half();
    check!(f16, u16, 15, 10);
    check!(f32, u32, 127, 23);
    check!(f64, u64, 1023, 52);
    check!(f128, u128, 16383, 112);
}
