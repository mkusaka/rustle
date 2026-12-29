#![feature(core_intrinsics)]
#![allow(internal_features)]

use std::arch::x86_64::*;
use std::sync::atomic::{AtomicUsize, Ordering};

static CALLS: AtomicUsize = AtomicUsize::new(0);

// A name and a compatible vector signature alone must never imply identity.
#[inline(never)]
fn as_i8x16(input: __m128i) -> __m128i {
    CALLS.fetch_add(1, Ordering::Relaxed);
    unsafe { _mm_xor_si128(input, _mm_set1_epi8(-1)) }
}

#[unsafe(no_mangle)]
#[target_feature(enable = "sse2")]
fn view_mask(input: &[u8; 16], byte: u8) -> u32 {
    let value = unsafe { _mm_loadu_si128(input.as_ptr().cast()) };
    let equal = _mm_cmpeq_epi8(value, _mm_set1_epi8(byte as i8));
    _mm_movemask_epi8(as_i8x16(equal)) as u32
}

fn main() {
    check_copy();
    check_nonoverlapping();
    // SAFETY: both copies have zero byte size. The aligned, non-null
    // pointers have no backing storage, so stray reads cannot go unnoticed.
    unsafe {
        std::intrinsics::copy_nonoverlapping(
            std::ptr::dangling::<u8>(), std::ptr::dangling_mut::<u8>(), 0,
        );
        std::intrinsics::copy_nonoverlapping(
            std::ptr::dangling::<()>(), std::ptr::dangling_mut::<()>(), usize::MAX,
        );
    }
    let data = std::array::from_fn::<_, 256, _>(|i| ((i * 5) % 13 + 128) as u8);
    for (i, bytes) in data.windows(16).enumerate() {
        let byte = bytes[i % 16];
        let mut mask = 0;
        for (j, &b) in bytes.iter().enumerate() {
            mask |= u32::from(b != byte) << j;
        }
        assert_eq!(unsafe { view_mask(bytes.try_into().unwrap(), byte) }, mask);
        assert_eq!(CALLS.load(Ordering::Relaxed), i + 1);
    }
}

// Include an eight-byte tail and force byte-aligned source and destination.
// All bytes outside the assigned array must remain untouched.
#[unsafe(no_mangle)]
pub fn copy_104(dst: &mut [u8; 104], src: &[u8; 104]) {
    *dst = *src;
}

#[repr(align(64))]
struct Aligned([u8; 64]);

#[inline(never)]
fn check_copy() {
    let bytes = std::hint::black_box(std::array::from_fn::<_, 128, _>(|i| i as u8));
    let mut dst = [0xff; 128];
    copy_104(
        (&mut dst[3..107]).try_into().unwrap(),
        bytes[1..105].try_into().unwrap(),
    );
    assert_eq!(&dst[..3], &[0xff; 3]);
    assert_eq!(&dst[3..107], &bytes[1..105]);
    assert_eq!(&dst[107..], &[0xff; 21]);

    let aligned = Aligned(bytes[..64].try_into().unwrap());
    let ptr = std::hint::black_box(aligned.0.as_ptr());
    assert_eq!(ptr.addr() % 64, 0);
    assert_eq!(aligned.0, bytes[..64]);
}

// Exercise the MIR intrinsic directly so the object check does not depend
// on whether the pointer API's precondition checks were inlined.
macro_rules! fixed_copy {
    ($name:ident, $n:expr) => {
        #[unsafe(no_mangle)]
        #[inline(never)]
        pub fn $name(dst: &mut [u8; $n], src: &[u8; $n]) {
            // SAFETY: these disjoint arrays each contain exactly $n bytes.
            unsafe { std::intrinsics::copy_nonoverlapping(src.as_ptr(), dst.as_mut_ptr(), $n) }
        }
    };
}

fixed_copy!(copy_zero, 0);
fixed_copy!(copy_3, 3);
fixed_copy!(copy_16, 16);
fixed_copy!(copy_31, 31);
fixed_copy!(copy_32, 32);
fixed_copy!(copy_64, 64);
fixed_copy!(copy_65, 65);

#[unsafe(no_mangle)]
#[inline(never)]
pub fn copy_words(dst: &mut [u32; 7], src: &[u32; 7]) {
    // SAFETY: both arrays contain seven words and are disjoint.
    unsafe { std::intrinsics::copy_nonoverlapping(src.as_ptr(), dst.as_mut_ptr(), 7) }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn copy_dynamic(dst: &mut [u8], src: &[u8]) {
    assert_eq!(dst.len(), src.len());
    // SAFETY: both slices contain the same number of bytes and are disjoint.
    unsafe { std::intrinsics::copy_nonoverlapping(src.as_ptr(), dst.as_mut_ptr(), src.len()) }
}

fn check_nonoverlapping() {
    let bytes = std::hint::black_box(std::array::from_fn::<_, 80, _>(|i| (i * 3) as u8));
    macro_rules! check {
        ($name:ident, $n:expr) => {{
            let mut dst = [0xff; 80];
            $name(
                (&mut dst[3..3 + $n]).try_into().unwrap(),
                bytes[1..1 + $n].try_into().unwrap(),
            );
            assert_eq!(&dst[..3], &[0xff; 3]);
            assert_eq!(&dst[3..3 + $n], &bytes[1..1 + $n]);
            assert!(dst[3 + $n..].iter().all(|&b| b == 0xff));
        }};
    }
    check!(copy_zero, 0);
    check!(copy_3, 3);
    check!(copy_16, 16);
    check!(copy_31, 31);
    check!(copy_32, 32);
    check!(copy_64, 64);
    check!(copy_65, 65);
    let words = std::hint::black_box([1, 2, 3, 4, 5, 6, u32::MAX]);
    let mut dst = [0; 7];
    copy_words(&mut dst, &words);
    assert_eq!(dst, words);

    let mut dst = [0; 80];
    copy_dynamic(&mut dst, &bytes);
    assert_eq!(dst, bytes);
}
