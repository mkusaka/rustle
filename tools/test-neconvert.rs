//! Bit-exact AVX-NE-CONVERT probes, called via the scalar backend only.
#![feature(link_llvm_intrinsics, simd_ffi)]
#![allow(internal_features, improper_ctypes)]
use std::arch::x86_64::*;
use std::array::from_fn;
use std::mem::transmute;

fn half(word: u16) -> u32 {
    let sign = u32::from(word & 0x8000) << 16;
    let fraction = u32::from(word & 1023);
    let exponent = u32::from(word >> 10) & 31;
    let value = match (exponent, fraction) {
        (0, _) => ((fraction as f32) / 16_777_216.0).to_bits(),
        (31, 0) => f32::INFINITY.to_bits(),
        (31, _) => 0x7fc0_0000 | (fraction << 13),
        _ => ((exponent + 112) << 23) | (fraction << 13),
    };
    sign | value
}

fn widen(word: u16) -> u32 {
    u32::from(if word & 0x7f80 == 0 {
        word & 0x8000
    } else {
        word
    }) << 16
}

fn narrow(bits: u32) -> u16 {
    let hi = (bits >> 16) as u16;
    match f32::from_bits(bits).classify() {
        std::num::FpCategory::Subnormal => hi & 0x8000,
        std::num::FpCategory::Nan => hi | 0x40,
        _ => {
            let lo = bits as u16;
            hi + u16::from(lo > 0x8000 || (lo == 0x8000 && hi & 1 == 1))
        }
    }
}

macro_rules! conversions {
    ($width:literal, $vector:ty, $lanes:literal, $words:literal) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name=concat!("llvm.x86.vbcstnebf162ps", $width)]
            fn broadcast_bf(src: *const u16) -> $vector;
            #[link_name=concat!("llvm.x86.vbcstnesh2ps", $width)]
            fn broadcast_half(src: *const u16) -> $vector;
            #[link_name=concat!("llvm.x86.vcvtneebf162ps", $width)]
            fn even_bf(src: *const u16) -> $vector;
            #[link_name=concat!("llvm.x86.vcvtneobf162ps", $width)]
            fn odd_bf(src: *const u16) -> $vector;
            #[link_name=concat!("llvm.x86.vcvtneeph2ps", $width)]
            fn even_half(src: *const u16) -> $vector;
            #[link_name=concat!("llvm.x86.vcvtneoph2ps", $width)]
            fn odd_half(src: *const u16) -> $vector;
            #[link_name=concat!("llvm.x86.vcvtneps2bf16", $width)]
            fn pack(src: $vector) -> __m128bh;
        }
        // SAFETY: Pointers cover the full input, except for broadcasts
        // whose source is exactly one word. Vector sizes match the arrays.
        unsafe {
            for n in (0..=u16::MAX).step_by($words) {
                let data: [u16; $words] = from_fn(|i| n + i as u16);
                let ptr = data.as_ptr();
                let b0: [u32; $lanes] = transmute(even_bf(ptr));
                let b1: [u32; $lanes] = transmute(odd_bf(ptr));
                let h0: [u32; $lanes] = transmute(even_half(ptr));
                let h1: [u32; $lanes] = transmute(odd_half(ptr));
                assert_eq!(b0, from_fn(|i| widen(data[i * 2])));
                assert_eq!(b1, from_fn(|i| widen(data[i * 2 + 1])));
                assert_eq!(h0, from_fn(|i| half(data[i * 2])));
                assert_eq!(h1, from_fn(|i| half(data[i * 2 + 1])));
                let b: [u32; $lanes] = transmute(broadcast_bf(&n));
                let h: [u32; $lanes] = transmute(broadcast_half(&n));
                assert_eq!(b, [widen(n); $lanes]);
                assert_eq!(h, [half(n); $lanes]);
            }
            for n in (0..=u16::MAX).step_by($lanes) {
                for lo in [0, 1, 0x7fff, 0x8000, 0x8001, 0xffff] {
                    let data: [u32; $lanes] = from_fn(|i| (u32::from(n + i as u16) << 16) | lo);
                    let got: [u16; 8] = transmute(pack(transmute::<[u32; $lanes], $vector>(data)));
                    assert_eq!(got, from_fn(|i| data.get(i).copied().map_or(0, narrow)));
                }
            }
        }
    }};
}

fn main() {
    conversions!("128", __m128, 4, 8);
    conversions!("256", __m256, 8, 16);
}
