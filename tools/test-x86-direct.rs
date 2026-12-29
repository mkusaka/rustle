//! Direct LLVM names whose public stdarch wrappers use other lowerings.
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::arch::x86_64::*;
use std::hint::black_box;
use std::mem::transmute;

#[repr(simd)]
#[derive(Clone, Copy)]
struct Floats([f32; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Words([u32; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Half([u16; 8]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Wide([u64; 2]);

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.x86.sse2.pslli.w"]
    fn left16(x: Half, count: i32) -> Half;
    #[link_name = "llvm.x86.sse2.psrli.w"]
    fn right16(x: Half, count: i32) -> Half;
    #[link_name = "llvm.x86.sse2.psrai.w"]
    fn signed16(x: Half, count: i32) -> Half;
    #[link_name = "llvm.x86.sse2.pslli.q"]
    fn left64(x: Wide, count: i32) -> Wide;
    #[link_name = "llvm.x86.sse2.psrli.q"]
    fn right64(x: Wide, count: i32) -> Wide;
    #[link_name = "llvm.x86.sse.movmsk.ps"]
    fn mask(x: Floats) -> i32;
    #[link_name = "llvm.x86.sse3.hadd.ps"]
    fn hadd(x: Floats, y: Floats) -> Floats;
    #[link_name = "llvm.x86.sse2.pslli.d"]
    fn shift(x: Words, count: i32) -> Words;
    #[link_name = "llvm.x86.sse2.psrli.d"]
    fn logical(x: Words, count: i32) -> Words;
    #[link_name = "llvm.x86.sse2.psrai.d"]
    fn arithmetic(x: Words, count: i32) -> Words;
}

#[target_feature(enable = "sse3")]
fn horizontal() {
    let a = Floats(black_box([1.0, 2.0, -1.0, -8.0]));
    let b = Floats(black_box([3.0, 4.0, 0.5, 5.0]));
    // SAFETY: SSE3 is enabled and both views have four f32 lanes.
    unsafe {
        let direct: [f32; 4] = transmute(hadd(a, b));
        let public: [f32; 4] = transmute(_mm_hadd_ps(
            transmute::<Floats, __m128>(a),
            transmute::<Floats, __m128>(b),
        ));
        assert_eq!(direct, [3.0, -9.0, 7.0, 5.5]);
        assert_eq!(direct, public);
    }
}

fn main() {
    // SAFETY: SSE2 is baseline on x86-64. Each vector view has 128 bits.
    unsafe {
        for n in 0..16 {
            let input = Floats(black_box(std::array::from_fn(|i| {
                if n & (1 << i) != 0 { -0.0 } else { 0.0 }
            })));
            assert_eq!(mask(input), n);
            assert_eq!(
                mask(input),
                _mm_movemask_ps(transmute::<Floats, __m128>(input))
            );
        }
        let x = black_box([0, 1, 0x8000_0001, u32::MAX]);
        let h = black_box([0, 1, 2, 7, 0x7fff, 0x8000, 0x8001, u16::MAX]);
        let q = black_box([0x8000_0000_0000_0001, u64::MAX]);
        let counts = [-1, 0, 1, 7, 15, 16, 31, 32, 63, 64, 255, 256, 257, i32::MAX];
        for count in black_box(counts) {
            let n = count as u32;
            let hl: [u16; 8] = transmute(left16(Half(h), count));
            let hr: [u16; 8] = transmute(right16(Half(h), count));
            let hs: [i16; 8] = transmute(signed16(Half(h), count));
            assert_eq!(hl, h.map(|v| v.checked_shl(n).unwrap_or(0)));
            assert_eq!(hr, h.map(|v| v.checked_shr(n).unwrap_or(0)));
            assert_eq!(hs, h.map(|v| (v as i16) >> n.min(15)));
            let ql: [u64; 2] = transmute(left64(Wide(q), count));
            let qr: [u64; 2] = transmute(right64(Wide(q), count));
            assert_eq!(ql, q.map(|v| v.checked_shl(n).unwrap_or(0)));
            assert_eq!(qr, q.map(|v| v.checked_shr(n).unwrap_or(0)));
            let got: [u32; 4] = transmute(shift(Words(x), count));
            assert_eq!(got, x.map(|v| v.checked_shl(count as u32).unwrap_or(0)));
            let unsigned: [u32; 4] = transmute(logical(Words(x), count));
            assert_eq!(unsigned, x.map(|v| v.checked_shr(count as u32).unwrap_or(0)));
            let signed: [i32; 4] = transmute(arithmetic(Words(x), count));
            assert_eq!(signed, x.map(|v| (v as i32) >> (count as u32).min(31)));
        }
        let direct: [u32; 4] = transmute(shift(Words(x), 7));
        let public: [u32; 4] = transmute(_mm_slli_epi32::<7>(transmute::<[u32; 4], __m128i>(x)));
        assert_eq!(direct, public);
        if is_x86_feature_detected!("sse3") {
            horizontal();
        }
    }
}
