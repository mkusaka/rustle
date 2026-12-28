//! Compare regular codegen and -Zforce-intrinsic-fallback against arithmetic
//! in a wider type, including signed addends and shift count zero.
#![feature(core_intrinsics)]
#![allow(internal_features)]
use std::hint::black_box;
use std::intrinsics::{carrying_mul_add, unchecked_funnel_shl, unchecked_funnel_shr};

macro_rules! multiply {
    ($t:ty, $low:ty, $wide:ty) => {{
        let cases: [$t; 7] = black_box([<$t>::MIN, <$t>::MAX, !0, !1, 0, 1, 43]);
        for a in cases {
            for b in cases {
                for c in cases {
                    for d in cases {
                        let wide = (a as $wide) * (b as $wide) + (c as $wide) + (d as $wide);
                        let expected = (wide as $low, (wide >> <$t>::BITS) as $t);
                        assert_eq!(carrying_mul_add(a, b, c, d), expected);
                    }
                }
            }
        }
    }};
}

macro_rules! funnel {
    ($t:ty) => {{
        let width = <$t>::BITS;
        let cases: [$t; 4] = black_box([0, 1, 131, !1]);
        for a in cases {
            for b in cases {
                for shift in 0..width {
                    let l = (a << shift) | b.checked_shr(width - shift).unwrap_or(0);
                    let r = (b >> shift) | a.checked_shl(width - shift).unwrap_or(0);
                    unsafe {
                        assert_eq!(unchecked_funnel_shl(a, b, shift), l);
                        assert_eq!(unchecked_funnel_shr(a, b, shift), r);
                    }
                }
            }
        }
    }};
}

fn main() {
    multiply!(u8, u8, u16);
    multiply!(u16, u16, u32);
    multiply!(u32, u32, u64);
    multiply!(u64, u64, u128);
    multiply!(usize, usize, u128);
    multiply!(i8, u8, i16);
    multiply!(i16, u16, i32);
    multiply!(i32, u32, i64);
    multiply!(i64, u64, i128);
    multiply!(isize, usize, i128);
    funnel!(u8);
    funnel!(u16);
    funnel!(u32);
    funnel!(u64);
    funnel!(usize);
    funnel!(u128);
}
