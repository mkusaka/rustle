//! Legacy x86 scalar arithmetic preserves the unused lanes bit for bit.
#![feature(link_llvm_intrinsics, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::arch::x86_64::*;
use std::hint::black_box;
use std::mem::transmute;

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.x86.sse.add.ss"]
    fn add_ss(a: __m128, b: __m128) -> __m128;
    #[link_name = "llvm.x86.sse.sub.ss"]
    fn sub_ss(a: __m128, b: __m128) -> __m128;
    #[link_name = "llvm.x86.sse.mul.ss"]
    fn mul_ss(a: __m128, b: __m128) -> __m128;
    #[link_name = "llvm.x86.sse.div.ss"]
    fn div_ss(a: __m128, b: __m128) -> __m128;
    #[link_name = "llvm.x86.sse.sqrt.ss"]
    fn sqrt_ss(a: __m128) -> __m128;
    #[link_name = "llvm.x86.sse.sqrt.ps"]
    fn sqrt_ps(a: __m128) -> __m128;
    #[link_name = "llvm.x86.sse2.add.sd"]
    fn add_sd(a: __m128d, b: __m128d) -> __m128d;
    #[link_name = "llvm.x86.sse2.sub.sd"]
    fn sub_sd(a: __m128d, b: __m128d) -> __m128d;
    #[link_name = "llvm.x86.sse2.mul.sd"]
    fn mul_sd(a: __m128d, b: __m128d) -> __m128d;
    #[link_name = "llvm.x86.sse2.div.sd"]
    fn div_sd(a: __m128d, b: __m128d) -> __m128d;
    #[link_name = "llvm.x86.sse2.sqrt.sd"]
    fn sqrt_sd(a: __m128d) -> __m128d;
    #[link_name = "llvm.x86.sse2.sqrt.pd"]
    fn sqrt_pd(a: __m128d) -> __m128d;
    #[link_name = "llvm.x86.avx.sqrt.ps.256"]
    fn sqrt_ps256(a: __m256) -> __m256;
    #[link_name = "llvm.x86.avx.sqrt.pd.256"]
    fn sqrt_pd256(a: __m256d) -> __m256d;
}

#[target_feature(enable = "avx")]
fn check_avx() {
    // SAFETY: AVX checked by the caller. Both views are 256 bits.
    unsafe {
        let x = black_box([4.0f32, 9., -0., 25., 36., 49., 64., 81.]);
        let a: [f32; 8] = transmute(sqrt_ps256(transmute(x)));
        let expected = [2.0f32, 3., -0., 5., 6., 7., 8., 9.];
        assert_eq!(a.map(f32::to_bits), expected.map(f32::to_bits));
        let y = black_box([f64::INFINITY, 4., -1., -0.]);
        let b: [f64; 4] = transmute(sqrt_pd256(transmute(y)));
        assert_eq!(b[0], f64::INFINITY);
        assert_eq!(b[1], 2.);
        assert!(b[2].is_nan());
        assert_eq!(b[3].to_bits(), (-0f64).to_bits());
    }
}

fn main() {
    // SAFETY: SSE and SSE2 are baseline features on x86-64. The high
    // signaling NaNs must pass through scalar operations unchanged.
    unsafe {
        let x = black_box([9f32, f32::from_bits(0xff80_0001), -0., 25.]);
        let a: __m128 = transmute(x);
        let b: __m128 = transmute(black_box([2f32, 1., 1., 1.]));
        let check_ss = |v: __m128, low: f32| {
            let bits: [u32; 4] = transmute(v);
            assert_eq!(bits, [low, x[1], x[2], x[3]].map(f32::to_bits));
        };
        check_ss(add_ss(a, b), 11.);
        check_ss(sub_ss(a, b), 7.);
        check_ss(mul_ss(a, b), 18.);
        check_ss(div_ss(a, b), 4.5);
        check_ss(sqrt_ss(a), 3.);
        let packed: [f32; 4] = transmute(sqrt_ps(a));
        assert_eq!(packed[0], 3.);
        assert!(packed[1].is_nan());
        assert_eq!(packed[2].to_bits(), (-0f32).to_bits());
        assert_eq!(packed[3], 5.);

        let y = black_box([16f64, f64::from_bits(0x7ff0_0000_0000_0001)]);
        let c: __m128d = transmute(y);
        let d: __m128d = transmute(black_box([-4f64, 2.]));
        let check_sd = |v: __m128d, low: f64| {
            let bits: [u64; 2] = transmute(v);
            assert_eq!(bits, [low, y[1]].map(f64::to_bits));
        };
        check_sd(add_sd(c, d), 12.);
        check_sd(sub_sd(c, d), 20.);
        check_sd(mul_sd(c, d), -64.);
        check_sd(div_sd(c, d), -4.);
        check_sd(sqrt_sd(c), 4.);
        let packed: [f64; 2] = transmute(sqrt_pd(c));
        assert_eq!(packed[0], 4.);
        assert!(packed[1].is_nan());
        if is_x86_feature_detected!("avx") {
            check_avx();
        }
    }
}
