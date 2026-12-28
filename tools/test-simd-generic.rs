//! Validate core SIMD intrinsics independently of stdarch and CPU feature flags.
#![feature(core_intrinsics, repr_simd)]
#![allow(internal_features)]
use std::array::from_fn;
use std::hint::black_box;
use std::intrinsics::simd::*;
use std::mem::transmute;

macro_rules! masks {
    ($lanes:literal, $bytes:literal $(, $scalar:ty)?) => {{
        #[repr(simd)]
        #[derive(Copy, Clone)]
        struct V([i8; $lanes]);
        let mask = black_box(from_fn::<_, $lanes, _>(|i| if i % 3 == 1 || i + 1 == $lanes { -1i8 } else { 0i8 }));
        let mut packed = [0u8; $bytes];
        for (i, &value) in mask.iter().enumerate() {
            packed[i / 8] |= (value as u8 & 1) << (i % 8);
        }
        // Non-power-of-two vectors can have tail padding. Read only the lanes.
        let unpack = |v: V| unsafe { std::ptr::read((&v as *const V).cast::<[i8; $lanes]>()) };
        let yes = V([-1; $lanes]);
        let no = V([0; $lanes]);
        unsafe {
            let bytes: [u8; $bytes] = simd_bitmask(V(mask));
            assert_eq!(bytes, packed);
            assert_eq!(unpack(simd_select_bitmask(packed, yes, no)), mask);
            $(
                let bits: $scalar = simd_bitmask(V(mask));
                let mut expected = [0; size_of::<$scalar>()];
                expected[..$bytes].copy_from_slice(&packed);
                assert_eq!(bits, <$scalar>::from_le_bytes(expected));
                let high = <$scalar>::MAX.checked_shl($lanes).unwrap_or(0);
                assert_eq!(unpack(simd_select_bitmask(bits | high, yes, no)), mask);
            )?
        }
    }};
}

macro_rules! arithmetic {
    ($t:ty) => {{
        #[repr(simd)]
        #[derive(Copy, Clone)]
        struct V([$t; 4]);
        let n = <$t>::BITS;
        let a = black_box([0x7d as $t, !0, 0x49, 11]);
        let b = black_box([5 as $t, 23, !0, 0x81]);
        let k = black_box([0 as $t, 1, (n / 2) as $t, (n - 1) as $t]);
        unsafe {
            let l = simd_funnel_shl(V(a), V(b), V(k));
            let r = simd_funnel_shr(V(a), V(b), V(k));
            let p = simd_carryless_mul(V(a), V(b));
            let l = transmute::<V, [$t; 4]>(l);
            let r = transmute::<V, [$t; 4]>(r);
            let p = transmute::<V, [$t; 4]>(p);
            for i in 0..4 {
                let shift = k[i] as u32;
                assert_eq!(
                    l[i],
                    (a[i] << shift) | b[i].checked_shr(n - shift).unwrap_or(0)
                );
                assert_eq!(
                    r[i],
                    (b[i] >> shift) | a[i].checked_shl(n - shift).unwrap_or(0)
                );
                let mut expected = 0;
                for j in 0..n {
                    if a[i] & (1 << j) != 0 {
                        expected ^= b[i] << j;
                    }
                }
                assert_eq!(p[i], expected);
            }
        }
    }};
}

fn main() {
    masks!(3, 1, u8);
    masks!(10, 2, u16);
    masks!(17, 3, u32);
    masks!(65, 9, u128);
    masks!(137, 18);
    arithmetic!(u8);
    arithmetic!(u16);
    arithmetic!(u32);
    arithmetic!(u64);
}
