#![feature(core_intrinsics)]
#![allow(internal_features)]

use std::hint::black_box;
use std::intrinsics::write_bytes;

#[unsafe(no_mangle)]
#[inline(never)]
pub fn repeat_bytes(dst: &mut [u8; 31], byte: u8) {
    *dst = [byte; 31];
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn fill_zero(dst: &mut [u8; 64]) {
    // SAFETY: all 64 bytes are writable, with only byte alignment.
    unsafe { write_bytes(dst.as_mut_ptr(), 0, 64) }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn fill_words(dst: &mut [u32; 7], byte: u8) {
    // SAFETY: the count is in words, giving exactly 28 bytes.
    unsafe { write_bytes(dst.as_mut_ptr(), byte, 7) }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn fill_large(dst: &mut [u8; 65], byte: u8) {
    // SAFETY: all 65 bytes are writable.
    unsafe { write_bytes(dst.as_mut_ptr(), byte, 65) }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn fill_dynamic(dst: &mut [u8], byte: u8) {
    // SAFETY: the destination spans the entire slice.
    unsafe { write_bytes(dst.as_mut_ptr(), byte, dst.len()) }
}

fn main() {
    // SAFETY: aligned dangling pointers are valid for zero-byte operations.
    unsafe {
        write_bytes(std::ptr::dangling_mut::<u8>(), 1, 0);
        write_bytes(std::ptr::dangling_mut::<()>(), 1, usize::MAX);
    }
    let mut bytes = [0x55; 96];
    fill_zero((&mut bytes[3..67]).try_into().unwrap());
    assert_eq!(bytes[..3], [0x55; 3]);
    assert_eq!(bytes[3..67], [0; 64]);
    assert_eq!(bytes[67..], [0x55; 29]);

    for b in black_box([0, 1, 127, 128, 255]) {
        for start in 1..=16 {
            let mut dst = [0x55; 64];
            repeat_bytes((&mut dst[start..start + 31]).try_into().unwrap(), b);
            assert!(dst[..start].iter().all(|&x| x == 0x55));
            assert_eq!(dst[start..start + 31], [b; 31]);
            assert!(dst[start + 31..].iter().all(|&x| x == 0x55));
        }
        let mut words = [0; 7];
        fill_words(&mut words, b);
        assert_eq!(words, [u32::from_ne_bytes([b; 4]); 7]);
        let mut large = [0; 65];
        fill_large(&mut large, b);
        assert_eq!(large, [b; 65]);
        fill_dynamic(&mut large[1..64], !b);
        assert_eq!(large[1..64], [!b; 63]);
        assert_eq!((large[0], large[64]), (b, b));
    }
}
