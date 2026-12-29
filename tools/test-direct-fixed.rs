#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;

macro_rules! exercise {
    ($i:ident, $u:ident) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.smul.fix.", stringify!($i))]
            fn signed(a: $i, b: $i, scale: i32) -> $i;
            #[link_name = concat!("llvm.umul.fix.", stringify!($i))]
            fn unsigned(a: $u, b: $u, scale: i32) -> $u;
            #[link_name = concat!("llvm.smul.fix.sat.", stringify!($i))]
            fn sat(a: $i, b: $i, scale: i32) -> $i;
            #[link_name = concat!("llvm.umul.fix.sat.", stringify!($i))]
            fn usat(a: $u, b: $u, scale: i32) -> $u;
        }
        unsafe {
            assert_eq!(signed(black_box(-8), 6, 2), -12);
            assert_eq!(unsigned(black_box(8), 6, 2), 12);
            assert_eq!(sat(black_box($i::MIN), -1, 0), $i::MAX);
            assert_eq!(sat(black_box($i::MIN), 8, 2), $i::MIN);
            assert_eq!(sat(black_box($i::MIN), 4, 2), $i::MIN);
            assert_eq!(sat(black_box($i::MAX), 4, 2), $i::MAX);
            assert_eq!(usat(black_box($u::MAX), 4, 2), $u::MAX);
            assert_eq!(usat(black_box($u::MAX), $u::MAX, 2), $u::MAX);
            assert_eq!(usat(black_box($u::MAX), 2, 1), $u::MAX);
            assert_eq!(sat(black_box($i::MIN), $i::MIN, 1), $i::MAX);
        }
    }};
}

#[derive(Clone, Copy)]
#[repr(simd)]
struct V([i32; 4]);

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.smul.fix.sat.v4i32"]
    fn lanes(a: V, b: V, scale: i32) -> V;
}

fn main() {
    exercise!(i8, u8);
    exercise!(i16, u16);
    exercise!(i32, u32);
    exercise!(i64, u64);
    #[cfg(rustle_wide)]
    exercise!(i128, u128);
    let a = black_box(V([16, -16, i32::MIN, i32::MAX]));
    let b = black_box(V([-5, -5, 32, 32]));
    let result = unsafe { std::mem::transmute::<V, [i32; 4]>(lanes(a, b, 4)) };
    assert_eq!(result, [-5, 5, i32::MIN, i32::MAX]);
}
