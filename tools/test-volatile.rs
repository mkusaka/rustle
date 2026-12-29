//! Retain unused, repeated, unaligned and overlapping volatile accesses.
#![feature(core_intrinsics, link_llvm_intrinsics)]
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

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.memcpy.element.unordered.atomic.p0.p0.i32"]
    fn atomic_copy32(dst: *mut u8, src: *const u8, len: u32, width: u32);
    #[link_name = "llvm.memcpy.element.unordered.atomic.p0.p0.i64"]
    fn atomic_copy64(dst: *mut u8, src: *const u8, len: usize, width: u32);
    #[link_name = "llvm.memmove.element.unordered.atomic.p0.p0.i32"]
    fn atomic_move32(dst: *mut u8, src: *const u8, len: u32, width: u32);
    #[link_name = "llvm.memmove.element.unordered.atomic.p0.p0.i64"]
    fn atomic_move64(dst: *mut u8, src: *const u8, len: usize, width: u32);
    #[link_name = "llvm.memset.element.unordered.atomic.p0.i32"]
    fn atomic_set32(dst: *mut u8, src: u8, len: u32, width: u32);
    #[link_name = "llvm.memset.element.unordered.atomic.p0.i64"]
    fn atomic_set64(dst: *mut u8, src: u8, len: usize, width: u32);
    #[link_name = "llvm.memcpy.inline.p0.p0.i32"]
    fn inline_copy32(dst: *mut u8, src: *const u8, len: u32, volatile: bool);
    #[link_name = "llvm.memcpy.inline.p0.p0.i64"]
    fn inline_copy64(dst: *mut u8, src: *const u8, len: usize, volatile: bool);
    #[link_name = "llvm.memset.inline.p0.i32"]
    fn inline_set32(dst: *mut u8, value: u8, len: u32, volatile: bool);
    #[link_name = "llvm.memset.inline.p0.i64"]
    fn inline_set64(dst: *mut u8, value: u8, len: usize, volatile: bool);
    #[link_name = "llvm.memcpy.p0.p0.i32"]
    fn copy32(dst: *mut u8, src: *const u8, len: u32, volatile: bool);
    #[link_name = "llvm.memcpy.p0.p0.i64"]
    fn copy64(dst: *mut u8, src: *const u8, len: usize, volatile: bool);
    #[link_name = "llvm.memmove.p0.p0.i32"]
    fn move32(dst: *mut u8, src: *const u8, len: u32, volatile: bool);
    #[link_name = "llvm.memmove.p0.p0.i64"]
    fn move64(dst: *mut u8, src: *const u8, len: usize, volatile: bool);
    #[link_name = "llvm.memset.p0.i32"]
    fn set32(dst: *mut u8, value: u8, len: u32, volatile: bool);
    #[link_name = "llvm.memset.p0.i64"]
    fn set64(dst: *mut u8, value: u8, len: usize, volatile: bool);
}

#[unsafe(no_mangle)]
#[inline(never)]
fn volatile_direct(dst: &mut [u8; 4]) {
    unsafe {
        set32(dst.as_mut_ptr(), 0, 4, true);
        set32(dst.as_mut_ptr(), 0x87, 4, true);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
unsafe fn direct_inline_copy(dst: *mut u8, src: *const u8, dst2: *mut u8, src2: *const u8) {
    unsafe {
        inline_copy32(dst, src, 31, false);
        inline_copy64(dst2, src2, 64, false);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
unsafe fn direct_inline_fill(dst: *mut u8, dst2: *mut u8, value: u8) {
    unsafe {
        inline_set64(dst, value, 31, false);
        inline_set32(dst2, value, 64, false);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
unsafe fn direct_inline_large(dst: *mut u8, src: *const u8, pad: *mut u8, value: u8) {
    unsafe {
        inline_copy64(dst, src, 4095, false);
        inline_set32(pad, value, 65, false);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
unsafe fn direct_inline_volatile(dst: *mut u8, src: *const u8, pad: *mut u8, value: u8) {
    unsafe {
        // Even the overwritten transfers must still be present.
        inline_set64(dst, value, 4095, true);
        inline_copy32(dst, src, 4095, true);
        inline_copy64(pad, src, 65, true);
        inline_set32(pad, value, 65, true);
    }
}

fn check_large_inline() {
    let src: [u8; 4097] = std::array::from_fn(|i| i as u8);
    for transfer in [direct_inline_large, direct_inline_volatile] {
        let mut dst = [0xee; 4097];
        let mut pad = [0x31; 67];
        unsafe {
            transfer(
                dst.as_mut_ptr().add(1),
                src.as_ptr().add(1),
                pad.as_mut_ptr().add(1),
                std::hint::black_box(0x92),
            );
        }
        assert_eq!(&dst[1..4096], &src[1..4096]);
        assert_eq!((dst[0], dst[4096]), (0xee, 0xee));
        assert_eq!(&pad[1..66], &[0x92; 65]);
        assert_eq!((pad[0], pad[66]), (0x31, 0x31));
    }
}

fn check_inline() {
    let src: [u8; 98] = std::array::from_fn(|i| i as u8);
    let mut dst = [0xee; 98];
    let mut expected = dst;
    expected[1..32].copy_from_slice(&src[1..32]);
    expected[33..97].copy_from_slice(&src[33..97]);
    unsafe {
        let d = dst.as_mut_ptr();
        let s = src.as_ptr();
        direct_inline_copy(d.add(1), s.add(1), d.add(33), s.add(33));
    }
    assert_eq!(dst, expected);
    expected[1..32].fill(0xd1);
    expected[33..97].fill(0xd1);
    unsafe {
        let d = dst.as_mut_ptr();
        direct_inline_fill(d.add(1), d.add(33), std::hint::black_box(0xd1));
    }
    assert_eq!(dst, expected);
}

fn check_direct() {
    let mut word = [1u8; 4];
    volatile_direct(&mut word);
    assert_eq!(word, [0x87; 4]);
    // LLVM permits null pointers on zero-length transfers.
    unsafe {
        let p = std::ptr::null_mut();
        inline_copy32(p, p, 0, true);
        inline_set64(p, 0, 0, false);
        copy32(p, p, 0, true);
        copy64(p, p, 0, false);
        move32(p, p, 0, false);
        move64(p, p, 0, true);
        set32(p, 1, 0, false);
        set64(p, 2, 0, true);
    }
    let src = std::hint::black_box(std::array::from_fn::<_, 72, _>(|i| i as u8));
    for n in std::hint::black_box([0usize, 1, 3, 8, 15, 16, 31, 32, 64, 65]) {
        let mut dst = [0xa5; 72];
        let mut expected = dst;
        let p = dst.as_mut_ptr();
        unsafe { copy32(p.add(1), src.as_ptr().add(3), n as u32, false) };
        expected[1..1 + n].copy_from_slice(&src[3..3 + n]);
        assert_eq!(dst, expected);
        unsafe { set64(p.add(1), 0xf1, n, true) };
        expected[1..1 + n].fill(0xf1);
        assert_eq!(dst, expected);
        unsafe { copy64(p.add(3), src.as_ptr().add(1), n, true) };
        expected[3..3 + n].copy_from_slice(&src[1..1 + n]);
        assert_eq!(dst, expected);
        unsafe { set32(p.add(3), 0x73, n as u32, false) };
        expected[3..3 + n].fill(0x73);
        assert_eq!(dst, expected);

        for (from, to) in [(0, 3), (3, 0), (1, 1)] {
            let mut expected = src;
            expected.copy_within(from..from + n, to);
            let mut a = src;
            let mut b = src;
            let x = a.as_mut_ptr();
            let y = b.as_mut_ptr();
            unsafe {
                move32(x.add(to), x.add(from), n as u32, true);
                move64(y.add(to), y.add(from), n, false);
            }
            assert_eq!(a, expected);
            assert_eq!(b, expected);
        }
    }
}

// Dedicated symbols allow the object check to verify the store widths.
macro_rules! atomic_copy {
    ($name:ident, $width:literal) => {
        #[unsafe(no_mangle)]
        #[inline(never)]
        unsafe fn $name(dst: *mut u8, src: *const u8, bytes: usize) {
            unsafe { atomic_copy64(dst, src, bytes, $width) }
        }
    };
}

atomic_copy!(atomic_byte, 1);
atomic_copy!(atomic_word, 2);
atomic_copy!(atomic_dword, 4);
atomic_copy!(atomic_qword, 8);

fn check_atomic<const W: u32>(copy: unsafe fn(*mut u8, *const u8, usize)) {
    let width = W as usize;
    let zero = std::hint::black_box(0usize);
    for p in [std::ptr::null_mut::<u8>(), std::ptr::without_provenance_mut(1)] {
        unsafe {
            copy(p, p, zero);
            atomic_copy32(p, p, zero as u32, W);
            atomic_move32(p, p, zero as u32, W);
            atomic_move64(p, p, zero, W);
            atomic_set32(p, 0xab, zero as u32, W);
            atomic_set64(p, 0xcd, zero, W);
        }
    }
    #[derive(Clone, Copy)]
    #[repr(align(8))]
    struct Aligned([u8; 80]);
    let src = Aligned(std::array::from_fn(|i| (i * 37) as u8));
    for n in std::hint::black_box([0, 1, 2, 7]) {
        let len = n * width;
        let mut dst = Aligned([0xa5; 80]);
        let mut expected = dst.0;
        let s = src.0.as_ptr();
        unsafe {
            copy(dst.0.as_mut_ptr().add(width), s, len);
            expected[width..width + len].copy_from_slice(&src.0[..len]);
            assert_eq!(dst.0, expected);
            atomic_set32(dst.0.as_mut_ptr().add(width), 0xee, len as u32, W);
            expected[width..width + len].fill(0xee);
            assert_eq!(dst.0, expected);
            atomic_copy32(dst.0.as_mut_ptr().add(width), s, len as u32, W);
            expected[width..width + len].copy_from_slice(&src.0[..len]);
            assert_eq!(dst.0, expected);
            atomic_set64(dst.0.as_mut_ptr().add(width), 0x91, len, W);
            expected[width..width + len].fill(0x91);
            assert_eq!(dst.0, expected);
        }
        for (from, to) in [(0, width), (width, 0), (width, width)] {
            let mut a = src;
            let mut b = src;
            let x = a.0.as_mut_ptr();
            let y = b.0.as_mut_ptr();
            let mut expected = src.0;
            expected.copy_within(from..from + len, to);
            unsafe {
                atomic_move32(x.add(to), x.add(from), len as u32, W);
                atomic_move64(y.add(to), y.add(from), len, W);
            }
            assert_eq!(a.0, expected);
            assert_eq!(b.0, expected);
        }
    }
}

fn main() {
    check_atomic::<1>(atomic_byte);
    check_atomic::<2>(atomic_word);
    check_atomic::<4>(atomic_dword);
    check_atomic::<8>(atomic_qword);
    check_direct();
    check_inline();
    check_large_inline();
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
