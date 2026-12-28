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

macro_rules! byte_comparisons {
    ($n:literal, $mask:ty) => {{
        #[repr(simd)]
        #[derive(Copy, Clone)]
        struct V([i8; $n]);
        #[repr(simd)]
        struct U([u8; $n]);
        let a = black_box(from_fn::<_, $n, _>(|i| (i as u8).wrapping_mul(37) as i8));
        for index in 0..$n {
            let b = black_box(from_fn(|i| if i == index { a[i] } else { !a[i] }));
            // SAFETY: The vector types have the same lane width and count.
            // The comparison results are all-ones or zero masks.
            unsafe {
                let eq: V = simd_eq(V(a), V(b));
                let unsigned: V = simd_eq(U(a.map(|x| x as u8)), U(b.map(|x| x as u8)));
                let lt: V = simd_lt(V(a), V(b));
                assert_eq!(simd_bitmask::<_, $mask>(eq), 1 << index);
                assert_eq!(simd_bitmask::<_, $mask>(unsigned), 1 << index);
                assert_eq!(
                    transmute::<V, [i8; $n]>(eq),
                    from_fn(|i| if i == index { -1 } else { 0 })
                );
                assert_eq!(
                    transmute::<V, [i8; $n]>(lt),
                    from_fn(|i| if a[i] < b[i] { -1 } else { 0 })
                );
            }
        }
    }};
}

macro_rules! packed_bits {
    ($t:ty, $n:literal) => {{
        #[repr(simd)]
        #[derive(Copy, Clone)]
        struct V([$t; $n]);
        let a = black_box(from_fn::<_, $n, _>(|i| !(i as $t).wrapping_mul(17)));
        let b = black_box(from_fn::<_, $n, _>(|i| (i as $t).wrapping_add(71)));
        // Read only the initialized lanes, including for padded layouts.
        let lanes = |v: V| unsafe { std::ptr::read((&v as *const V).cast::<[$t; $n]>()) };
        unsafe {
            let mut v = V(a);
            v = simd_and(v, V(b));
            assert_eq!(lanes(v), from_fn(|i| a[i] & b[i]));
            assert_eq!(lanes(simd_or(V(a), V(b))), from_fn(|i| a[i] | b[i]));
            assert_eq!(lanes(simd_xor(V(a), V(b))), from_fn(|i| a[i] ^ b[i]));
            let value = black_box(!7 as $t);
            assert_eq!(lanes(simd_splat(value)), [value; $n]);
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
    masks!(16, 2, u16);
    masks!(32, 4, u32);
    masks!(64, 8, u64);
    // The pinned LLVM compiler does not reliably handle these non-power-of-two
    // byte arrays. Keep them enabled in every default Cranelift run.
    #[cfg(not(rustle_stock_simd_subset))]
    {
        masks!(17, 3, u32);
        masks!(65, 9, u128);
        masks!(137, 18);
    }
    byte_comparisons!(16, u16);
    byte_comparisons!(32, u32);
    byte_comparisons!(64, u64);
    packed_bits!(i8, 15);
    packed_bits!(u8, 16);
    packed_bits!(i8, 32);
    packed_bits!(u8, 64);
    packed_bits!(i16, 8);
    packed_bits!(i32, 8);
    packed_bits!(i64, 2);
    packed_bits!(i64, 4);
    packed_bits!(u128, 2);
    arithmetic!(u8);
    arithmetic!(u16);
    arithmetic!(u32);
    arithmetic!(u64);
}
