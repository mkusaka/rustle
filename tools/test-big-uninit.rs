//! Compile only. The x86-64 large-local adapter can spill multi-terabyte
//! arrays. Exercise GVN above its 1 MiB threshold on ARM64 within ordinary
//! Cranelift stack-slot limits.
#![no_std]
use core::mem::MaybeUninit;

#[cfg(target_arch = "aarch64")]
const SIZE: usize = 1 << 22;
#[cfg(not(target_arch = "aarch64"))]
const SIZE: usize = 1 << 42;

#[unsafe(no_mangle)]
pub extern "C" fn large_five(a: usize, b: u32, c: i32, d: u64, e: *const u8) -> u64 {
    let mut slot = MaybeUninit::<[u8; SIZE]>::uninit();
    core::hint::black_box(slot.as_mut_ptr());
    a as u64 ^ b as u64 ^ c as u64 ^ d ^ e as u64
}

#[repr(C)]
pub struct Out([usize; 4]);

#[unsafe(no_mangle)]
pub extern "C" fn large_return(a: usize, b: usize, c: usize, d: usize) -> Out {
    let mut slot = MaybeUninit::<[u8; SIZE]>::uninit();
    core::hint::black_box(slot.as_mut_ptr());
    Out([a, b, c, d])
}
