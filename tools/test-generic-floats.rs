//! Check the same generic intrinsic spellings on the stock and staged Ohm sysroots.
#![feature(core_intrinsics, f16, f128)]
#![allow(internal_features)]

use std::hint::black_box;
use std::intrinsics as math;

macro_rules! check {
    ($ty:ty) => {{
        const TIE: $ty = math::round_ties_even(2.5 as $ty);
        const PRODUCT: $ty = math::fmuladd(2.0 as $ty, 3.0, 1.0);
        assert_eq!(TIE, 2.0);
        assert_eq!(PRODUCT, 7.0);

        let x = black_box(-2.5 as $ty);
        assert_eq!(math::floor(x), -3.0);
        assert_eq!(math::ceil(x), -2.0);
        assert_eq!(math::trunc(x), -2.0);
        assert_eq!(math::round(x), -3.0);
        assert_eq!(math::round_ties_even(x), -2.0);
        let half = black_box(-0.5 as $ty);
        assert_eq!(math::round_ties_even(half).to_bits(), (-0.0 as $ty).to_bits());

        let one = black_box(1.0 as $ty);
        let eps = <$ty>::EPSILON;
        assert_eq!(math::fma(one + eps, one - eps, -one), -(eps * eps));
        let relaxed = math::fmuladd(one + eps, one - eps, -one);
        assert!(relaxed == 0.0 || relaxed == -(eps * eps));
        assert!(math::fmuladd(one, <$ty>::INFINITY, <$ty>::NEG_INFINITY).is_nan());
        assert_eq!(math::sqrt(one * 4.0), 2.0);
        assert_eq!(math::powf(one * 2.0, one * 3.0), 8.0);
        assert_eq!(math::powi(one * 2.0, black_box(-3)), 0.125);
        assert_eq!(math::powi(-one, black_box(16_777_217)), -1.0);
        assert_eq!(math::powi(-one, black_box(i32::MIN)), 1.0);
    }};
}

fn main() {
    check!(f16);
    check!(f32);
    check!(f64);
    check!(f128);
}
