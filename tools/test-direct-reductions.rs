//! Integer reduction names encode the lane count, bit width and comparison.
#![feature(link_llvm_intrinsics, portable_simd, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::simd::Simd;
use std::simd::num::{SimdFloat, SimdUint};

macro_rules! check {
    ($suffix:literal, $u:ty, $s:ty, $n:literal) => {{
        #[derive(Clone, Copy)]
        #[repr(simd)]
        struct V([$u; $n]);

        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.vector.reduce.add.", $suffix)]
            fn add(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.mul.", $suffix)]
            fn mul(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.and.", $suffix)]
            fn and(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.or.", $suffix)]
            fn or(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.xor.", $suffix)]
            fn xor(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.smin.", $suffix)]
            fn smin(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.smax.", $suffix)]
            fn smax(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.umin.", $suffix)]
            fn umin(x: V) -> $u;
            #[link_name = concat!("llvm.vector.reduce.umax.", $suffix)]
            fn umax(x: V) -> $u;
        }

        let top = (1 as $u) << (<$u>::BITS - 1);
        for start in 0..5 {
            let values = black_box(std::array::from_fn::<_, $n, _>(|i| {
                [top | 1, 7, <$u>::MAX, top - 1, 3][(i + start) % 5]
            }));
            let signed = values.map(|x| x as $s);
            let x = V(values);
            // SAFETY: All signatures match the fixed-width integer overload.
            unsafe {
                assert_eq!(add(x), values.into_iter().fold(0, <$u>::wrapping_add));
                assert_eq!(mul(x), values.into_iter().fold(1, <$u>::wrapping_mul));
                assert_eq!(and(x), values.into_iter().fold(!0, |a, b| a & b));
                assert_eq!(or(x), values.into_iter().fold(0, |a, b| a | b));
                assert_eq!(xor(x), values.into_iter().fold(0, |a, b| a ^ b));
                assert_eq!(umin(x), values.into_iter().min().unwrap());
                assert_eq!(umax(x), values.into_iter().max().unwrap());
                assert_eq!(smin(x), signed.into_iter().min().unwrap() as $u);
                assert_eq!(smax(x), signed.into_iter().max().unwrap() as $u);
            }
        }
    }};
}

fn public_reductions() {
    let lanes = black_box([1u64 << 63, 7, u64::MAX, 1]);
    let x = Simd::from_array(lanes);
    assert_eq!(x.reduce_min(), 1);
    assert_eq!(x.reduce_max(), u64::MAX);
    assert_eq!(x.reduce_sum(), lanes.into_iter().fold(0, u64::wrapping_add));
    assert_eq!(x.reduce_product(), 1 << 63);

    let v = Simd::from_array(black_box([f32::NAN, 2.0, -3.0, f32::NAN]));
    assert_eq!(v.reduce_min(), -3.0);
    assert_eq!(v.reduce_max(), 2.0);
    let nan = Simd::from_array(black_box([f64::NAN; 4]));
    assert!(nan.reduce_min().is_nan() && nan.reduce_max().is_nan());
    let neg = Simd::from_array(black_box([-0.0f64; 4]));
    assert_eq!(neg.reduce_sum().to_bits(), (-0.0f64).to_bits());
    assert_eq!(neg.reduce_product().to_bits(), 0);
}

fn main() {
    check!("v16i8", u8, i8, 16);
    check!("v8i16", u16, i16, 8);
    check!("v4i32", u32, i32, 4);
    check!("v1i64", u64, i64, 1);
    check!("v3i64", u64, i64, 3);
    check!("v2i128", u128, i128, 2);
    public_reductions();
}
