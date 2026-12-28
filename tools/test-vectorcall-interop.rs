//! Compile the no_std control object with stock rustc and the executable with Rustle.
#![feature(abi_vectorcall, simd_ffi)]
#![cfg_attr(feature = "control", no_std)]
#![allow(improper_ctypes, improper_ctypes_definitions)]

use core::arch::x86_64::{__m128, _mm_cvtss_f32};

#[derive(Clone, Copy)]
#[repr(C)]
pub struct Pair(u8, u16);

#[derive(Clone, Copy)]
#[repr(C)]
pub struct Record([u64; 3]);

#[cfg(feature = "control")]
unsafe extern "vectorcall" {
    fn callback(pair: Pair, a: u32, b: u64, x: __m128, y: f64, z: __m128) -> Record;
}

#[cfg(feature = "control")]
#[unsafe(no_mangle)]
pub extern "vectorcall" fn control(
    pair: Pair,
    a: u32,
    b: u64,
    offset: u64,
    x: __m128,
    y: f64,
    z: __m128,
) -> u64 {
    // SAFETY: SSE is baseline on x86-64. The Rustle object defines callback
    // with this signature. Its indirect result occupies the first register.
    unsafe {
        if pair.0 != 11
            || pair.1 != 257
            || a != 13
            || b != 17
            || offset != 23
            || _mm_cvtss_f32(x) != 29.
            || y != 31.
            || _mm_cvtss_f32(z) != 37.
        {
            return 0;
        }
        let Record([first, second, third]) = callback(pair, a, b, z, y, x);
        first ^ second ^ third ^ offset
    }
}

#[cfg(not(feature = "control"))]
unsafe extern "vectorcall" {
    fn control(pair: Pair, a: u32, b: u64, offset: u64, x: __m128, y: f64, z: __m128) -> u64;
}

#[cfg(not(feature = "control"))]
#[unsafe(no_mangle)]
pub extern "vectorcall" fn callback(
    pair: Pair,
    a: u32,
    b: u64,
    x: __m128,
    y: f64,
    z: __m128,
) -> Record {
    // SAFETY: SSE is baseline on x86-64.
    let (lo, hi) = unsafe { (_mm_cvtss_f32(x) as u64, _mm_cvtss_f32(z) as u64) };
    Record([
        (pair.0 as u64) << 56 | (pair.1 as u64) << 40,
        (a as u64) << 32 | b << 24,
        lo << 16 | (y as u64) << 8 | hi,
    ])
}

#[cfg(not(feature = "control"))]
fn main() {
    use core::arch::x86_64::_mm_set1_ps;
    // SAFETY: The control object exports this exact signature.
    let value = unsafe {
        control(
            Pair(11, 257),
            13,
            17,
            23,
            _mm_set1_ps(29.),
            31.,
            _mm_set1_ps(37.),
        )
    };
    assert_eq!(value, 0x0b01_010d_1125_1f1d ^ 23);
    println!("vectorcall-ok");
}
