//! Compile only. Running these functions requires a multi-terabyte stack.
#![no_std]
use core::mem::MaybeUninit;

#[unsafe(no_mangle)]
pub extern "C" fn large_five(a: usize, b: u32, c: i32, d: u64, e: *const u8) -> u64 {
    let mut slot = MaybeUninit::<[u8; 1 << 42]>::uninit();
    core::hint::black_box(slot.as_mut_ptr());
    a as u64 ^ b as u64 ^ c as u64 ^ d ^ e as u64
}

#[repr(C)]
pub struct Out([usize; 4]);

#[unsafe(no_mangle)]
pub extern "C" fn large_return(a: usize, b: usize, c: usize, d: usize) -> Out {
    let mut slot = MaybeUninit::<[u8; 1 << 42]>::uninit();
    core::hint::black_box(slot.as_mut_ptr());
    Out([a, b, c, d])
}
