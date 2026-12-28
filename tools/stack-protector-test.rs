#![no_std]
#![feature(explicit_tail_calls)]
#![allow(incomplete_features)]

use core::hint::black_box;

#[repr(C, align(64))]
struct Frame {
    value: u64,
    bytes: [u8; 64],
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn guarded(x: u64, y: f64) -> u64 {
    let frame = Frame {
        value: x,
        bytes: [0; 64],
    };
    black_box(&frame).value.wrapping_add(y as u64)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn plain(x: u64) -> u64 {
    x.wrapping_add(1)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn indirect(x: u64) -> u64 {
    let f = black_box(plain as extern "C" fn(u64) -> u64);
    become f(x)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn direct(x: u64) -> u64 {
    become plain(x)
}
