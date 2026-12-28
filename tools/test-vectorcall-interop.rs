//! Compile the no_std control object with stock rustc and the executable with Rustle.
#![feature(abi_vectorcall, simd_ffi)]
#![cfg_attr(feature = "control", no_std)]
#![allow(improper_ctypes, improper_ctypes_definitions)]

use core::arch::x86_64::{__m128, _mm_cvtss_f32};
use core::cell::Cell;

#[derive(Clone, Copy)]
#[repr(C)]
pub struct Pair(u8, u16);

#[derive(Clone, Copy)]
#[repr(C)]
pub struct Record([u64; 3]);

#[repr(C)]
pub struct Vectors(__m128, __m128);

#[repr(C)]
pub struct Counted<'a>(&'a Cell<u64>, u64);

impl Drop for Counted<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get().wrapping_add(self.1));
    }
}

#[cfg(feature = "control")]
unsafe extern "vectorcall" {
    fn callback_vectors(tag: u64, value: Vectors, counter: Counted<'_>) -> Vectors;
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

#[cfg(feature = "control")]
#[unsafe(no_mangle)]
pub extern "vectorcall" fn control_vectors(
    tag: u64,
    value: Vectors,
    counter: Counted<'_>,
) -> Vectors {
    // SAFETY: The portable object implements the matching signature.
    // The callback takes ownership of the counter and drops it once.
    unsafe { callback_vectors(tag, Vectors(value.1, value.0), counter) }
}

#[cfg(not(feature = "control"))]
#[unsafe(no_mangle)]
pub extern "vectorcall" fn callback_vectors(
    tag: u64,
    value: Vectors,
    counter: Counted<'_>,
) -> Vectors {
    counter.0.set(counter.0.get().wrapping_add(tag));
    value
}

#[cfg(not(feature = "control"))]
unsafe extern "vectorcall" {
    fn control_vectors(tag: u64, value: Vectors, counter: Counted<'_>) -> Vectors;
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
    let seen = Cell::new(0);
    // SAFETY: Both objects share the same repr(C) types and signatures.
    // The counter borrows a live Cell throughout both calls.
    unsafe {
        let input = Vectors(_mm_set1_ps(41.), _mm_set1_ps(43.));
        let Vectors(left, right) = control_vectors(19, input, Counted(&seen, 23));
        assert_eq!((_mm_cvtss_f32(left), _mm_cvtss_f32(right)), (43., 41.));
    }
    assert_eq!(seen.get(), 42);
    println!("vectorcall-ok");
}
