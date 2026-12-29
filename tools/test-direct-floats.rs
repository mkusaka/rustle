//! Direct float operations must preserve signed zeros and NaN sign bits.
#![feature(f16, f128, link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::mem::transmute;

macro_rules! declarations {
    ($ty:ty, $suffix:literal) => {
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.fabs.", $suffix)]
            fn fabs(x: $ty) -> $ty;
            #[link_name = concat!("llvm.copysign.", $suffix)]
            fn copy(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.minimum.", $suffix)]
            fn minimum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.maximum.", $suffix)]
            fn maximum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.minnum.", $suffix)]
            fn minnum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.maxnum.", $suffix)]
            fn maxnum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.minimumnum.", $suffix)]
            fn minimumnum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.maximumnum.", $suffix)]
            fn maximumnum(x: $ty, y: $ty) -> $ty;
        }
    };
}

macro_rules! check_width {
    ($ty:ty, $scalar:literal, $n:literal, $vector:literal) => {{
        type F = $ty;
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct V([F; $n]);

        fn verify(x: F, y: F, results: [F; 8]) {
            let [abs, signed, low, high, lo, hi, lo_num, hi_num] = results;
            let sign = (-0.0 as F).to_bits();
            let magnitude = x.to_bits() & !sign;
            assert_eq!(abs.to_bits(), magnitude);
            assert_eq!(signed.to_bits(), magnitude | (y.to_bits() & sign));

            if x.is_nan() || y.is_nan() {
                assert!(low.is_nan() && high.is_nan());
                for v in [lo, hi, lo_num, hi_num] {
                    if x.is_nan() && y.is_nan() {
                        assert!(v.is_nan());
                    } else {
                        // Rustle picks the numeric result even for sNaN.
                        let number = if x.is_nan() { y } else { x };
                        assert_eq!(v.to_bits(), number.to_bits());
                    }
                }
            } else {
                let (small, large) = if x == y {
                    // Opposite zeros are equal in Rust comparisons.
                    (x.to_bits() | y.to_bits(), x.to_bits() & y.to_bits())
                } else if x < y {
                    (x.to_bits(), y.to_bits())
                } else {
                    (y.to_bits(), x.to_bits())
                };
                for v in [low, lo, lo_num] {
                    assert_eq!(v.to_bits(), small);
                }
                for v in [high, hi, hi_num] {
                    assert_eq!(v.to_bits(), large);
                }
            }
        }

        fn scalar(x: F, y: F) {
            declarations!(F, $scalar);
            unsafe {
                let out = [
                    fabs(x),
                    copy(x, y),
                    minimum(x, y),
                    maximum(x, y),
                    minnum(x, y),
                    maxnum(x, y),
                    minimumnum(x, y),
                    maximumnum(x, y),
                ];
                verify(x, y, out);
            }
        }

        fn vector(x: [F; $n], y: [F; $n]) {
            declarations!(V, $vector);
            let (a, b) = (V(x), V(y));
            unsafe {
                let out = [
                    fabs(a),
                    copy(a, b),
                    minimum(a, b),
                    maximum(a, b),
                    minnum(a, b),
                    maxnum(a, b),
                    minimumnum(a, b),
                    maximumnum(a, b),
                ]
                .map(|v| transmute::<V, [F; $n]>(v));
                for i in 0..$n {
                    verify(x[i], y[i], out.map(|lanes| lanes[i]));
                }
            }
        }

        let values: [F; 10] = black_box([
            -0.0,
            0.0,
            3.5,
            -6.0,
            F::from_bits(1),
            F::INFINITY,
            F::NEG_INFINITY,
            F::from_bits(F::NAN.to_bits() | 7),
            F::from_bits(F::INFINITY.to_bits() | 3),
            F::from_bits(F::NEG_INFINITY.to_bits() | 5),
        ]);
        for i in 0..values.len() {
            for j in 0..values.len() {
                scalar(values[i], values[j]);
                vector(
                    std::array::from_fn(|k| values[(i + k) % values.len()]),
                    std::array::from_fn(|k| values[(j + 3 * k) % values.len()]),
                );
            }
        }
    }};
}

fn main() {
    check_width!(f16, "f16", 8, "v8f16");
    check_width!(f32, "f32", 4, "v4f32");
    check_width!(f64, "f64", 2, "v2f64");
    check_width!(f128, "f128", 2, "v2f128");
}
