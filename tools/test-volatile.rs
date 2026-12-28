//! Retain unused, repeated, unaligned and overlapping volatile accesses.
#![feature(core_intrinsics)]
#![allow(internal_features)]
use std::intrinsics::{
    unaligned_volatile_load, unaligned_volatile_store, volatile_copy_memory,
    volatile_copy_nonoverlapping_memory, volatile_set_memory,
};

#[unsafe(no_mangle)]
#[inline(never)]
fn volatile_discard(ptr: &u32) {
    unsafe {
        let _ = std::ptr::read_volatile(ptr);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
fn volatile_repeat(ptr: &u32) -> u32 {
    unsafe { std::ptr::read_volatile(ptr) ^ std::ptr::read_volatile(ptr) }
}

#[unsafe(no_mangle)]
#[inline(never)]
fn volatile_writes(ptr: &mut u32) {
    unsafe {
        std::ptr::write_volatile(ptr, 1);
        std::ptr::write_volatile(ptr, 2);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
fn volatile_unaligned(bytes: &[u8; 6]) {
    unsafe {
        let _ = unaligned_volatile_load(bytes.as_ptr().add(1).cast::<u32>());
    }
}

fn check_width<const N: usize>() {
    let mut buf = [0x55u8; 80];
    let value = std::array::from_fn::<_, N, _>(|i| i as u8 + 1);
    unsafe {
        let ptr = buf.as_mut_ptr().add(1).cast::<[u8; N]>();
        unaligned_volatile_store(ptr, value);
        assert_eq!(unaligned_volatile_load(ptr), value);
    }
    assert_eq!(buf[0], 0x55);
    assert_eq!(buf[N + 1], 0x55);
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(C)]
struct Padded {
    tag: u8,
    word: u64,
    tail: [u8; 9],
}

fn check_aggregate() {
    // The padding in this value does not have to be initialized, even
    // when the fields are. Never inspect the padding as Rust values.
    let mut dst = std::mem::MaybeUninit::<Padded>::uninit();
    let value = Padded {
        tag: 1,
        word: u64::MAX - 2,
        tail: [17; 9],
    };
    unsafe {
        std::ptr::write_volatile(dst.as_mut_ptr(), value);
        let result = std::ptr::read_volatile(dst.as_ptr());
        assert_eq!(result, value);
        let mut partial = std::mem::MaybeUninit::<u64>::uninit();
        std::ptr::write_volatile(&mut partial, std::mem::MaybeUninit::uninit());
        let _ = std::ptr::read_volatile(&partial);
    }
}

fn main() {
    check_aggregate();
    let mut cell = 0u32;
    volatile_discard(&cell);
    assert_eq!(volatile_repeat(&cell), 0);
    volatile_writes(&mut cell);
    assert_eq!(cell, 2);
    volatile_unaligned(&[1; 6]);
    check_width::<0>();
    check_width::<1>();
    check_width::<2>();
    check_width::<3>();
    check_width::<4>();
    check_width::<8>();
    check_width::<16>();
    check_width::<65>();
    let mut bytes = [0xffu8; 18];
    unsafe {
        let p = bytes.as_mut_ptr().add(1).cast::<u128>();
        unaligned_volatile_store(p, 0x112233445566778899aabbccddeeff00);
        assert_eq!(
            unaligned_volatile_load(p),
            0x112233445566778899aabbccddeeff00
        );
        assert_eq!(bytes[0], 255);
        assert_eq!(bytes[17], 255);
    }
    for (src, dst, len) in [(0, 1, 6), (2, 0, 6), (1, 1, 4), (0, 8, 0)] {
        let mut v = [0u16, 1, 2, 3, 4, 5, 6, 7];
        let mut expected = v;
        expected.copy_within(src..src + len, dst);
        let p = v.as_mut_ptr();
        unsafe {
            volatile_copy_memory(p.add(dst), p.add(src), len);
        }
        assert_eq!(v, expected);
    }
    let mut dst = [0u32; 4];
    let src = [1u32, 2, 3, 4];
    unsafe {
        volatile_copy_nonoverlapping_memory(dst.as_mut_ptr(), src.as_ptr(), src.len());
        volatile_set_memory(dst.as_mut_ptr().add(1), 0x5a, 2);
    }
    assert_eq!(dst, [1, 0x5a5a5a5a, 0x5a5a5a5a, 4]);
}
