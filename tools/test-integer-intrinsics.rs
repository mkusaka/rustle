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
    disjoint();
    wide();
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

// Use base 2^32 and full sign extension up to 256 bits. This reference
// requires neither 128-bit multiplication nor a double-width integer type.
fn reference(values: [u128; 4], signed: bool) -> (u128, u128) {
    let [a, b, c, d]: [[u32; 8]; 4] = values.map(|x| {
        std::array::from_fn(|i| {
            if i < 4 {
                (x >> (32 * i)) as u32
            } else if signed && (x as i128) < 0 {
                u32::MAX
            } else {
                0
            }
        })
    });
    let mut out = [0u32; 8];
    let mut carry = 0u64;
    for k in 0..8 {
        let sum = c[k] as u64 + d[k] as u64 + carry;
        out[k] = sum as u32;
        carry = sum >> 32;
    }
    for i in 0..8 {
        carry = 0;
        for j in 0..(8 - i) {
            let sum = a[i] as u64 * b[j] as u64 + out[i + j] as u64 + carry;
            out[i + j] = sum as u32;
            carry = sum >> 32;
        }
    }
    let join = |digits: &[u32]| {
        digits
            .iter()
            .rev()
            .fold(0u128, |n, &digit| (n << 32) | digit as u128)
    };
    (join(&out[..4]), join(&out[4..]))
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn signed_mac(a: i128, b: i128, c: i128, d: i128) -> (u128, i128) {
    carrying_mul_add(a, b, c, d)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn unsigned_mac(a: u128, b: u128, c: u128, d: u128) -> (u128, u128) {
    carrying_mul_add(a, b, c, d)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn signed_min(a: i128, b: i128) -> i128 {
    std::intrinsics::integer_min(a, b)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn unsigned_max(a: u128, b: u128) -> u128 {
    std::intrinsics::integer_max(a, b)
}

fn wide() {
    let cases = black_box([
        0u128,
        1,
        !0,
        !1,
        1 << 127,
        (1 << 127) - 1,
        u64::MAX as u128,
        1 << 64,
        0xabcd_0123_7fff_5544_eeff_0001_ffff_fffe,
    ]);
    for a in cases {
        for b in cases {
            let (x, y) = (a as i128, b as i128);
            assert_eq!(unsigned_max(a, b), if a > b { a } else { b });
            assert_eq!(signed_min(x, y), if x < y { x } else { y });
            assert_eq!(
                std::intrinsics::integer_min(a, b),
                if a < b { a } else { b }
            );
            assert_eq!(
                std::intrinsics::integer_max(x, y),
                if x > y { x } else { y }
            );
            for c in cases {
                for d in cases {
                    let expected = reference([a, b, c, d], false);
                    assert_eq!(unsigned_mac(a, b, c, d), expected);
                    assert_eq!(a.carrying_mul_add(b, c, d), expected);
                    let (lo, hi) = signed_mac(x, y, c as i128, d as i128);
                    assert_eq!((lo, hi as u128), reference([a, b, c, d], true));
                }
            }
        }
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn merge_u128(a: u128, b: u128) -> u128 {
    // SAFETY: The mask excludes every bit already set in a.
    unsafe { std::intrinsics::disjoint_bitor(a, b & !a) }
}

fn disjoint() {
    macro_rules! check {
        ($($ty:ty),*) => {$({
            let inputs = black_box([<$ty>::MIN, <$ty>::MAX, 0, 1, !0, 85, !85]);
            for a in inputs {
                for b in inputs {
                    // SAFETY: The two values have no common bits.
                    let got = unsafe { std::intrinsics::disjoint_bitor(a, b & !a) };
                    assert_eq!(got, a | b);
                }
            }
        })*};
    }
    check!(
        u8, u16, u32, u64, u128, usize, i8, i16, i32, i64, i128, isize
    );
    let a = black_box(0xaaaa_5555_ffff_ffff_0000_1100_2200_3300);
    assert_eq!(merge_u128(a, black_box(!0)), u128::MAX);
    for (x, y) in black_box([(false, false), (false, true), (true, false)]) {
        // SAFETY: None of these pairs contains two true values.
        assert_eq!(unsafe { std::intrinsics::disjoint_bitor(x, y) }, x | y);
    }
}
