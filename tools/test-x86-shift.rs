//! Legacy PSLLI/PSRLI/PSRAI declarations have a full 32-bit count.
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::mem::transmute;

macro_rules! check {
    ($feature:literal, $op:literal, $suffix:literal, $ty:ty, $len:literal, $shift:ident, $limit:expr) => {{
        #[repr(simd)]
        struct V([$ty; $len]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.x86.", $feature, ".", $op, ".", $suffix)]
            fn shift(x: V, n: i32) -> V;
        }
        let input: [$ty; $len] = black_box(std::array::from_fn(|i| {
            let base = [<$ty>::MIN + 3, <$ty>::MAX, -1i64 as $ty, 0x25][i % 4];
            base.wrapping_sub(i as $ty)
        }));
        let bits = <$ty>::BITS as i32;
        for count in [
            0,
            1,
            7,
            15,
            bits - 1,
            bits,
            bits + 1,
            255,
            256,
            257,
            -1,
            i32::MIN,
            i32::MAX,
        ] {
            let expected = input.map(|x| x.$shift(count as u32).unwrap_or_else(|| $limit(x)));
            // SAFETY: SSE2 is baseline and AVX2 calls are feature-gated.
            let actual: [$ty; $len] = unsafe { transmute(shift(V(input), black_box(count))) };
            assert_eq!(
                actual, expected,
                "{}.{}.{} count={count}",
                $feature, $op, $suffix
            );
        }
    }};
}

macro_rules! shifts {
    ($isa:literal, $w:literal, $d:literal, $q:literal) => {{
        check!($isa, "pslli", "w", u16, $w, checked_shl, |_| 0);
        check!($isa, "pslli", "d", u32, $d, checked_shl, |_| 0);
        check!($isa, "pslli", "q", u64, $q, checked_shl, |_| 0);
        check!($isa, "psrli", "w", u16, $w, checked_shr, |_| 0);
        check!($isa, "psrli", "d", u32, $d, checked_shr, |_| 0);
        check!($isa, "psrli", "q", u64, $q, checked_shr, |_| 0);
        check!($isa, "psrai", "w", i16, $w, checked_shr, |x: i16| x >> 15);
        check!($isa, "psrai", "d", i32, $d, checked_shr, |x: i32| x >> 31);
    }};
}

#[target_feature(enable = "avx2")]
fn wide() {
    shifts!("avx2", 16, 8, 4);
}

fn main() {
    shifts!("sse2", 8, 4, 2);
    if is_x86_feature_detected!("avx2") {
        // SAFETY: AVX2 was detected above.
        unsafe { wide() };
    }
}
