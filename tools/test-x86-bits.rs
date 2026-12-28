//! Check scalar lowerings directly without calling a target-feature wrapper
//! on a CPU which lacks SSE4a, TBM or VP2INTERSECT.
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]
use std::array::from_fn;
use std::hint::black_box;
use std::mem::transmute;

macro_rules! intersect {
    ($suffix:literal, $lane:ty, $n:literal, $mask:ty) => {{
        #[repr(simd)]
        struct V([$lane; $n]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.x86.avx512.vp2intersect.", $suffix)]
            fn compare(x: V, y: V) -> ($mask, $mask);
        }
        let x: [$lane; $n] = black_box(from_fn(|i| (i % 4) as $lane - 1));
        for seed in [-1, 2, 7] {
            let y: [$lane; $n] = black_box(from_fn(|i| (i % 3) as $lane + seed));
            let bits = |a: &[$lane], b: &[$lane]| {
                a.iter()
                    .enumerate()
                    .fold(0, |acc, (i, v)| acc | (<$mask>::from(b.contains(v)) << i))
            };
            // SAFETY: The declaration matches the stdarch vector ABI.
            let got = unsafe { compare(V(x), V(y)) };
            assert_eq!(got, (bits(&x, &y), bits(&y, &x)), $suffix);
        }
    }};
}

#[repr(simd)]
struct Q([i64; 2]);
#[repr(simd)]
struct B([i8; 16]);
unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.x86.sse4a.extrq"]
    fn extr(x: Q, y: B) -> Q;
    #[link_name = "llvm.x86.sse4a.extrqi"]
    fn extri(x: Q, len: u8, idx: u8) -> Q;
    #[link_name = "llvm.x86.sse4a.insertq"]
    fn insert(x: Q, y: Q) -> Q;
    #[link_name = "llvm.x86.sse4a.insertqi"]
    fn inserti(x: Q, y: Q, len: u8, idx: u8) -> Q;
    #[link_name = "llvm.x86.tbm.bextri.u32"]
    fn field32(x: u32, ctrl: u32) -> u32;
    #[link_name = "llvm.x86.tbm.bextri.u64"]
    fn field64(x: u64, ctrl: u64) -> u64;
}

fn low(x: Q) -> u64 {
    // SAFETY: Two 64-bit lanes. Only the low lane is specified.
    let values: [u64; 2] = unsafe { transmute(x) };
    values[0]
}

fn carry_flags() {
    use std::arch::x86_64::*;
    macro_rules! check {
        ($ty:ty, $add:ident, $sub:ident, $adx:ident) => {{
            let max = <$ty>::MAX;
            for flag in 0..=u8::MAX {
                let flag = black_box(flag);
                let bit = <$ty>::from(flag != 0);
                for (a, b) in [(0, 0), (max, 0), (0, max), (max, max), (7, 7), (max - 4, 5)] {
                    let mut out = 0;
                    let (sum, first) = a.overflowing_add(b);
                    let (expected, second) = sum.overflowing_add(bit);
                    let want = (u8::from(first | second), expected);
                    assert_eq!(($add(flag, a, b, &mut out), out), want);
                    if is_x86_feature_detected!("adx") {
                        // SAFETY: checked the target feature above.
                        assert_eq!((unsafe { $adx(flag, a, b, &mut out) }, out), want);
                    }
                    let (diff, first) = a.overflowing_sub(b);
                    let (expected, second) = diff.overflowing_sub(bit);
                    assert_eq!(
                        ($sub(flag, a, b, &mut out), out),
                        (u8::from(first | second), expected)
                    );
                }
            }
        }};
    }
    check!(u32, _addcarry_u32, _subborrow_u32, _addcarryx_u32);
    check!(u64, _addcarry_u64, _subborrow_u64, _addcarryx_u64);
}

fn unaligned_loads() {
    use std::arch::x86_64::*;
    let data = black_box(from_fn::<_, 64, _>(|i| (i * 3 + 2) as u8));
    for i in 0..=32 {
        let ptr = data[i..].as_ptr();
        // SAFETY: Every enabled instruction has enough bytes through the
        // end of the array. LDDQU does not require aligned pointers.
        unsafe {
            if is_x86_feature_detected!("sse3") {
                let a: [u8; 16] = transmute(_mm_lddqu_si128(ptr.cast()));
                assert_eq!(&a, &data[i..i + 16]);
            }
            if is_x86_feature_detected!("avx") {
                let b: [u8; 32] = transmute(_mm256_lddqu_si256(ptr.cast()));
                assert_eq!(&b, &data[i..i + 32]);
            }
        }
    }
    if is_x86_feature_detected!("avx2") {
        // SAFETY: All enabled indices address four readable bytes within
        // data. Disabled lanes must not access their out-of-range indices.
        unsafe {
            let p = data[16..].as_ptr().cast::<i32>();
            let word = |i: usize| i32::from_ne_bytes(data[i..i + 4].try_into().unwrap());
            let src = _mm_set1_epi32(55);
            let indices = _mm_setr_epi32(-13, -1, i32::MAX, 23);
            let mask = _mm_setr_epi32(-1, i32::MIN, 1, -1);
            let got: [i32; 4] = transmute(_mm_mask_i32gather_epi32::<1>(src, p, indices, mask));
            assert_eq!(got, [word(3), word(15), 55, word(39)]);
            let indices = _mm_set_epi64x(i64::MAX, 5);
            let mask = _mm_setr_epi32(-1, 0, -1, -1);
            let got: [i32; 4] = transmute(_mm_mask_i64gather_epi32::<1>(src, p, indices, mask));
            assert_eq!(got, [word(21), 55, 0, 0]);
        }
    }
}

fn main() {
    unaligned_loads();
    carry_flags();
    intersect!("d.128", i32, 4, u8);
    intersect!("d.256", i32, 8, u8);
    intersect!("d.512", i32, 16, u16);
    intersect!("q.128", i64, 2, u8);
    intersect!("q.256", i64, 4, u8);
    intersect!("q.512", i64, 8, u8);
    let x = black_box(0xfedc_ba98_7654_3210_u64);
    let y = black_box(0x0123_4567_89ab_cdef_u64);
    let a = || Q([x as i64, 0]);
    let b = |ctrl| Q([y as i64, ctrl]);
    // SAFETY: The signatures match stdarch. Length and index pairs select
    // nonempty in-range fields for SSE4a, or (0,0) for a whole quadword.
    unsafe {
        assert_eq!(field32(x as u32, 0x0404), 1);
        assert_eq!(field32(x as u32, 0xff00), x as u32);
        assert_eq!(field32(x as u32, 0x0420), 0);
        assert_eq!(field64(x, 0xff3c), 15);
        assert_eq!(field64(x, 0x0040), 0);
        assert_eq!(field64(x, 0), 0);
        assert_eq!(low(extri(a(), 8, 16)), 0x54);
        assert_eq!(low(extri(a(), 0, 0)), x);
        assert_eq!(low(inserti(a(), b(0), 0, 0)), y);
        assert_eq!(low(inserti(a(), b(0), 8, 16)), (x & !0xff0000) | 0xef0000);
        for len in 1..64 {
            let mask = (1_u64 << len) - 1;
            let idx = 64 - len;
            let ctrl = black_box((idx << 8) | len);
            let bytes: B = transmute([ctrl, 0_i64]);
            assert_eq!(low(extr(a(), bytes)), x >> idx);
            assert_eq!(low(insert(a(), b(ctrl))), (x & !(mask << idx)) | (y << idx));
        }
    }
}
