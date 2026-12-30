// Compare direct scalar and vector intrinsics to the target's long double ABI.
#![feature(f128, link_llvm_intrinsics)]
#![cfg_attr(vectors, feature(repr_simd, simd_ffi))]
#![allow(internal_features, improper_ctypes)]
use std::hint::black_box;
#[cfg(vectors)]
use std::mem::transmute;

#[cfg(vectors)]
#[derive(Clone, Copy)]
#[repr(simd)]
struct Pair<T>([T; 2]);

fn check(op: &str, x: f128, actual: f128, reference: f128) {
    if !(actual.is_nan() && reference.is_nan()) {
        assert_eq!(actual.to_bits(), reference.to_bits(), "{op}({x:?})");
    }
}

macro_rules! compare {
    ($op:ident, $x:ident $(, $y:ident : $ty:ty, $scalar:literal, $vector:literal)?) => {{
        unsafe extern "C" {
            #[link_name = concat!(stringify!($op), "l")]
            fn reference(x: f128 $(, $y: $ty)?) -> f128;
        }
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.", stringify!($op), ".f128" $(, $scalar)?)]
            fn scalar(x: f128 $(, $y: $ty)?) -> f128;
            #[cfg(vectors)]
            #[link_name = concat!("llvm.", stringify!($op), ".v2f128" $(, $vector)?)]
            fn vector(x: Pair<f128> $(, $y: Pair<$ty>)?) -> Pair<f128>;
        }
        unsafe {
            #[cfg(vectors)]
            let lanes: [f128; 2] = transmute(vector(Pair($x) $(, Pair($y))?));
            for i in 0..2 {
                let expected = reference($x[i] $(, $y[i])?);
                check(stringify!($op), $x[i], scalar($x[i] $(, $y[i])?), expected);
                #[cfg(vectors)]
                check(stringify!($op), $x[i], lanes[i], expected);
            }
        }
    }};
}

fn main() {
    for x in black_box([
        [0.0_f128, -0.0],
        [0.125, -0.75],
        [0.5, 2.5],
        [1.0 + f128::EPSILON, f128::MIN_POSITIVE],
        [f128::NAN, f128::INFINITY],
    ]) {
        let y = black_box([1.75_f128, -3.0]);
        let n = black_box([-4_i32, 7]);
        compare!(acos, x);
        compare!(asin, x);
        compare!(atan, x);
        compare!(atan2, x, y: f128, "", "");
        compare!(cos, x);
        compare!(cosh, x);
        compare!(exp, x);
        compare!(exp2, x);
        compare!(exp10, x);
        compare!(ldexp, x, n: i32, ".i32", ".v2i32");
        compare!(log, x);
        compare!(log2, x);
        compare!(log10, x);
        compare!(nearbyint, x);
        compare!(pow, x, y: f128, "", "");
        compare!(sin, x);
        compare!(sinh, x);
        compare!(tan, x);
        compare!(tanh, x);
        for (a, b) in x.into_iter().zip(y) {
            let results = [
                a.sin(),
                a.cos(),
                a.exp(),
                a.exp2(),
                a.ln(),
                a.log2(),
                a.log10(),
                a.powf(b),
                a.sqrt(),
                a.round_ties_even(),
                a.mul_add(b, -a),
            ];
            println!(
                "{:x?}",
                results.map(|n| if n.is_nan() {
                    f128::NAN.to_bits()
                } else {
                    n.to_bits()
                })
            );
        }
    }
}
