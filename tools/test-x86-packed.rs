//! Legacy SSE2, SSE4.1 and AVX2 saturating arithmetic and extrema.
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::mem::transmute;

macro_rules! check {
    ($name:expr, $ty:ty, $n:literal, $op:ident) => {{
        #[repr(simd)]
        struct V([$ty; $n]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = $name]
            fn apply(a: V, b: V) -> V;
        }
        let a: [$ty; $n] = black_box(std::array::from_fn(|i| match i {
            0 | 1 => <$ty>::MAX,
            2 | 3 => <$ty>::MIN,
            _ => <$ty>::MAX.wrapping_sub(i as $ty),
        }));
        let b: [$ty; $n] = black_box(std::array::from_fn(|i| match i {
            0 | 2 => 1,
            1 | 3 => -1i64 as $ty,
            _ => i as $ty,
        }));
        let expected = std::array::from_fn(|i| a[i].$op(b[i]));
        // SAFETY: Features checked by caller. V and the array have matching layouts.
        let actual: [$ty; $n] = unsafe { transmute(apply(V(a), V(b))) };
        assert_eq!(actual, expected, "{}", $name);
    }};
}

macro_rules! saturating {
    ($prefix:literal, $b:literal, $w:literal) => {{
        check!(concat!($prefix, "padds.b"), i8, $b, saturating_add);
        check!(concat!($prefix, "padds.w"), i16, $w, saturating_add);
        check!(concat!($prefix, "paddus.b"), u8, $b, saturating_add);
        check!(concat!($prefix, "paddus.w"), u16, $w, saturating_add);
        check!(concat!($prefix, "psubs.b"), i8, $b, saturating_sub);
        check!(concat!($prefix, "psubs.w"), i16, $w, saturating_sub);
        check!(concat!($prefix, "psubus.b"), u8, $b, saturating_sub);
        check!(concat!($prefix, "psubus.w"), u16, $w, saturating_sub);
    }};
}

macro_rules! extrema {
    ($isa:literal, $suffix:literal, $ty:ty, $n:literal) => {{
        check!(concat!("llvm.x86.", $isa, ".pmin", $suffix), $ty, $n, min);
        check!(concat!("llvm.x86.", $isa, ".pmax", $suffix), $ty, $n, max);
    }};
}

macro_rules! widening {
    ($name:literal, $src:ty, $dst:ty, $n:literal, $m:literal) => {{
        #[repr(simd)]
        struct Input([$src; $n]);
        #[repr(simd)]
        struct Output([$dst; $m]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = $name]
            fn multiply(a: Input, b: Input) -> Output;
        }
        // Odd lanes are ignored. Use different factors in each half.
        let a: [$src; $n] = black_box(std::array::from_fn(|i| {
            [<$src>::MAX, 7, 0x8000_0000u32 as $src, 5, 11, 4, 257, 1][i]
        }));
        let b: [$src; $n] = black_box(std::array::from_fn(|i| {
            [<$src>::MAX, 3, 17, 6, 13, 8, 65_537, 1][i]
        }));
        let expected = std::array::from_fn(|i| (a[2 * i] as $dst) * (b[2 * i] as $dst));
        // SAFETY: Caller checks the feature, and the result has half as many lanes.
        let actual: [$dst; $m] = unsafe { transmute(multiply(Input(a), Input(b))) };
        assert_eq!(actual, expected, $name);
    }};
}

#[target_feature(enable = "sse4.1")]
fn sse41() {
    widening!("llvm.x86.sse41.pmuldq", i32, i64, 4, 2);
    extrema!("sse41", "sb", i8, 16);
    extrema!("sse41", "uw", u16, 8);
    extrema!("sse41", "sd", i32, 4);
    extrema!("sse41", "ud", u32, 4);
}

#[target_feature(enable = "avx2")]
fn avx2() {
    widening!("llvm.x86.avx2.pmul.dq", i32, i64, 8, 4);
    widening!("llvm.x86.avx2.pmulu.dq", u32, u64, 8, 4);
    saturating!("llvm.x86.avx2.", 32, 16);
    extrema!("avx2", "s.b", i8, 32);
    extrema!("avx2", "u.b", u8, 32);
    extrema!("avx2", "s.w", i16, 16);
    extrema!("avx2", "u.w", u16, 16);
    extrema!("avx2", "s.d", i32, 8);
    extrema!("avx2", "u.d", u32, 8);
}

fn main() {
    widening!("llvm.x86.sse2.pmulu.dq", u32, u64, 4, 2);
    saturating!("llvm.x86.sse2.", 16, 8);
    extrema!("sse2", "u.b", u8, 16);
    extrema!("sse2", "s.w", i16, 8);
    // SAFETY: Runtime feature detection guards each call.
    unsafe {
        if is_x86_feature_detected!("sse4.1") {
            sse41();
        }
        if is_x86_feature_detected!("avx2") {
            avx2();
        }
    }
}
