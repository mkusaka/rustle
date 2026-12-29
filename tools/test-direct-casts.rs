//! Compare direct saturating casts against Rust casts and explicit edge values.
#![feature(f16, f128, link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::mem::transmute;

#[repr(simd)]
#[derive(Clone, Copy)]
struct Four<T>([T; 4]);

macro_rules! check_cast {
    ($float:ident, $int:ident, $uint:ident) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.fptosi.sat.", stringify!($int), ".", stringify!($float))]
            fn signed(x: $float) -> $int;
            #[link_name = concat!("llvm.fptoui.sat.", stringify!($int), ".", stringify!($float))]
            fn unsigned(x: $float) -> $uint;
            #[link_name = concat!(
                "llvm.fptosi.sat.v4",
                stringify!($int),
                ".v4",
                stringify!($float)
            )]
            fn signed_lanes(x: Four<$float>) -> Four<$int>;
            #[link_name = concat!(
                "llvm.fptoui.sat.v4",
                stringify!($int),
                ".v4",
                stringify!($float)
            )]
            fn unsigned_lanes(x: Four<$float>) -> Four<$uint>;
        }

        let values: [$float; 20] = black_box([
            $float::INFINITY,
            $float::NEG_INFINITY,
            $float::NAN,
            $float::from_bits($float::NEG_INFINITY.to_bits() | 1),
            0.0,
            -0.0,
            $float::from_bits(1),
            -$float::from_bits(1),
            2.75,
            -2.75,
            127.75,
            -128.75,
            255.5,
            256.5,
            $float::MIN,
            $float::MAX,
            $int::MIN as $float,
            $int::MAX as $float,
            $uint::MAX as $float,
            -1.0,
        ]);
        for &x in &values {
            let got = unsafe { (signed(x), unsigned(x)) };
            assert_eq!(got, (x as $int, x as $uint));
            if x.is_nan() {
                assert_eq!(got, (0, 0));
            } else if x == $float::INFINITY {
                assert_eq!(got, ($int::MAX, $uint::MAX));
            } else if x == $float::NEG_INFINITY {
                assert_eq!(got, ($int::MIN, 0));
            } else if x == -2.75 {
                assert_eq!(got, (-2, 0));
            }
        }
        for chunk in values.chunks_exact(4) {
            let x: [$float; 4] = chunk.try_into().unwrap();
            let a = unsafe { transmute::<Four<$int>, [$int; 4]>(signed_lanes(Four(x))) };
            let b = unsafe { transmute::<Four<$uint>, [$uint; 4]>(unsigned_lanes(Four(x))) };
            assert_eq!(a, x.map(|v| v as $int));
            assert_eq!(b, x.map(|v| v as $uint));
        }
    }};
}

macro_rules! check_width {
    ($float:ident) => {{
        check_cast!($float, i8, u8);
        check_cast!($float, i16, u16);
        check_cast!($float, i32, u32);
        check_cast!($float, i64, u64);
        check_cast!($float, i128, u128);
    }};
}

fn main() {
    check_width!(f16);
    check_width!(f32);
    check_width!(f64);
    check_width!(f128);

    #[repr(simd)]
    struct Pair([f32; 2]);
    #[repr(simd)]
    struct Bits([u16; 2]);
    unsafe extern "llvm-intrinsic" {
        #[link_name = "llvm.fptosi.sat.v2i16.v2f32"]
        fn raw(x: Pair) -> Bits;
    }
    let x = black_box([-1.5, -40000.0]);
    let bits = unsafe { transmute::<Bits, [u16; 2]>(raw(Pair(x))) };
    assert_eq!(bits, [0xffff, 0x8000]);
}
