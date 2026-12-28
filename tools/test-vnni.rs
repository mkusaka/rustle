//! Exercise register dot products without requiring AVX-VNNI-INT8/INT16
//! hardware. Only run this probe through the scalar Cranelift lowering.
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]
use std::array::from_fn;
use std::hint::black_box;
use std::mem::transmute;

macro_rules! check {
    ($name:literal, $width:literal, $lanes:literal, $n:literal, $a:ty, $b:ty) => {{
        #[repr(simd)]
        struct Acc([i32; $lanes]);
        #[repr(simd)]
        struct Left([$a; $n]);
        #[repr(simd)]
        struct Right([$b; $n]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.x86.", $name, "d.", $width)]
            fn wrapping(src: Acc, a: Left, b: Right) -> Acc;
            #[link_name = concat!("llvm.x86.", $name, "ds.", $width)]
            fn saturating(src: Acc, a: Left, b: Right) -> Acc;
        }
        for start in [i32::MIN, 0, i32::MAX] {
            let src = black_box([start; $lanes]);
            let a = black_box(from_fn(|i| [<$a>::MAX, <$a>::MIN, 1, 7][i % 4]));
            let b = black_box(from_fn(|i| [<$b>::MAX, 3, <$b>::MIN][i % 3]));
            // SAFETY: These declarations use the exact vector layouts of
            // stdarch. Both operations produce packed i32 lanes.
            let (wrap, sat): ([i32; $lanes], [i32; $lanes]) = unsafe {
                (
                    transmute::<Acc, [i32; $lanes]>(wrapping(Acc(src), Left(a), Right(b))),
                    transmute::<Acc, [i32; $lanes]>(saturating(Acc(src), Left(a), Right(b))),
                )
            };
            let group = $n / $lanes;
            for i in 0..$lanes {
                let sum = (i * group..(i + 1) * group).fold(i64::from(start), |acc, j| {
                    acc + i64::from(a[j]) * i64::from(b[j])
                });
                assert_eq!(wrap[i], sum as i32, "{} wrapping", $name);
                assert_eq!(
                    sat[i],
                    sum.clamp(i32::MIN as i64, i32::MAX as i64) as i32,
                    "{} saturating",
                    $name
                );
            }
        }
    }};
}

macro_rules! widths {
    ($name:literal, $a:ty, $b:ty, $short:literal, $long:literal) => {
        check!($name, "128", 4, $short, $a, $b);
        check!($name, "256", 8, $long, $a, $b);
    };
}

fn main() {
    widths!("avx2.vpdpbss", i8, i8, 16, 32);
    widths!("avx2.vpdpbsu", i8, u8, 16, 32);
    widths!("avx512.vpdpbus", u8, i8, 16, 32);
    widths!("avx2.vpdpbuu", u8, u8, 16, 32);
    widths!("avx512.vpdpwss", i16, i16, 8, 16);
    widths!("avx2.vpdpwsu", i16, u16, 8, 16);
    widths!("avx2.vpdpwus", u16, i16, 8, 16);
    widths!("avx2.vpdpwuu", u16, u16, 8, 16);
}
