#![no_std]
#![feature(rust_tail_cc)]
#![allow(incomplete_features)]

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn leaf(n: u64) -> u64 {
    n.wrapping_add(1)
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn many(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, h: u64) -> u64 {
    a ^ b ^ c ^ d ^ e ^ f ^ g ^ h
}

#[unsafe(no_mangle)]
pub extern "C" fn via_tail(n: u64) -> u64 {
    let call = core::hint::black_box(
        many as extern "tail" fn(u64, u64, u64, u64, u64, u64, u64, u64) -> u64,
    );
    call(1, 2, 3, 4, 5, 6, 7, n).wrapping_add(1)
}

#[unsafe(no_mangle)]
pub extern "C" fn wrapper(mut n: u64) -> u64 {
    unsafe { core::arch::asm!("inc {}", inout(reg) n, options(nostack)) }
    n
}
