//! Direct LLVM names whose public stdarch wrappers use other lowerings.
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::arch::x86_64::*;
use std::hint::black_box;
use std::mem::transmute;

#[repr(simd)]
#[derive(Clone, Copy)]
struct Floats([f32; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Doubles([f64; 2]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Bytes([u8; 16]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Words([u32; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Half([u16; 8]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Wide([u64; 2]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Pair128([u128; 2]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct FourWide([u64; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct EightWords([u32; 8]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct EightFloats([f32; 8]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct FourDoubles([f64; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Bytes256([u8; 32]);

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.x86.sse41.pblendvb"]
    fn blend_bytes(a: Bytes, b: Bytes, mask: Bytes) -> Bytes;
    #[link_name = "llvm.x86.sse41.blendvps"]
    fn blend_ps(a: Floats, b: Floats, mask: Floats) -> Floats;
    #[link_name = "llvm.x86.sse41.blendvpd"]
    fn blend_pd(a: Doubles, b: Doubles, mask: Doubles) -> Doubles;
    #[link_name = "llvm.x86.avx2.pblendvb"]
    fn blend_bytes256(a: Bytes256, b: Bytes256, mask: Bytes256) -> Bytes256;
    #[link_name = "llvm.x86.avx.blendv.ps.256"]
    fn blend_ps256(a: EightFloats, b: EightFloats, mask: EightFloats) -> EightFloats;
    #[link_name = "llvm.x86.avx.blendv.pd.256"]
    fn blend_pd256(a: FourDoubles, b: FourDoubles, mask: FourDoubles) -> FourDoubles;
    #[link_name = "llvm.x86.avx.maskload.ps"]
    fn load_ps(p: *const u8, mask: Words) -> Floats;
    #[link_name = "llvm.x86.avx.maskstore.ps"]
    fn store_ps(p: *mut u8, mask: Words, data: Floats);
    #[link_name = "llvm.x86.avx.maskload.ps.256"]
    fn load_ps256(p: *const u8, mask: EightWords) -> EightFloats;
    #[link_name = "llvm.x86.avx.maskstore.ps.256"]
    fn store_ps256(p: *mut u8, mask: EightWords, data: EightFloats);
    #[link_name = "llvm.x86.avx.maskload.pd"]
    fn load_pd(p: *const u8, mask: Wide) -> Doubles;
    #[link_name = "llvm.x86.avx.maskstore.pd"]
    fn store_pd(p: *mut u8, mask: Wide, data: Doubles);
    #[link_name = "llvm.x86.avx.maskload.pd.256"]
    fn load_pd256(p: *const u8, mask: FourWide) -> FourDoubles;
    #[link_name = "llvm.x86.avx.maskstore.pd.256"]
    fn store_pd256(p: *mut u8, mask: FourWide, data: FourDoubles);
    #[link_name = "llvm.x86.avx2.maskload.d"]
    fn load_d(p: *const u8, mask: Words) -> Words;
    #[link_name = "llvm.x86.avx2.maskstore.d"]
    fn store_d(p: *mut u8, mask: Words, data: Words);
    #[link_name = "llvm.x86.avx2.maskload.d.256"]
    fn load_d256(p: *const u8, mask: EightWords) -> EightWords;
    #[link_name = "llvm.x86.avx2.maskstore.d.256"]
    fn store_d256(p: *mut u8, mask: EightWords, data: EightWords);
    #[link_name = "llvm.x86.avx2.maskload.q"]
    fn load_q(p: *const u8, mask: Wide) -> Wide;
    #[link_name = "llvm.x86.avx2.maskstore.q"]
    fn store_q(p: *mut u8, mask: Wide, data: Wide);
    #[link_name = "llvm.x86.avx2.maskload.q.256"]
    fn load_q256(p: *const u8, mask: FourWide) -> FourWide;
    #[link_name = "llvm.x86.avx2.maskstore.q.256"]
    fn store_q256(p: *mut u8, mask: FourWide, data: FourWide);
    #[link_name = "llvm.x86.sse41.ptestz"]
    fn ptestz(a: Wide, b: Wide) -> i32;
    #[link_name = "llvm.x86.sse41.ptestc"]
    fn ptestc(a: Wide, b: Wide) -> i32;
    #[link_name = "llvm.x86.avx.ptestc.256"]
    fn ptestc256(a: FourWide, b: FourWide) -> i32;
    #[link_name = "llvm.x86.avx.vtestz.ps"]
    fn vtestz_ps(a: Floats, b: Floats) -> i32;
    #[link_name = "llvm.x86.avx.vtestc.ps"]
    fn vtestc_ps(a: Floats, b: Floats) -> i32;
    #[link_name = "llvm.x86.avx.vtestz.pd"]
    fn vtestz_pd(a: Doubles, b: Doubles) -> i32;
    #[link_name = "llvm.x86.avx.vtestc.pd"]
    fn vtestc_pd(a: Doubles, b: Doubles) -> i32;
    #[link_name = "llvm.fshl.i8"]
    fn fshl_i8(a: u8, b: u8, shift: u8) -> u8;
    #[link_name = "llvm.fshl.i128"]
    fn fshl_i128(a: u128, b: u128, shift: u128) -> u128;
    #[link_name = "llvm.fshl.v4i32"]
    fn fshl_v4i32(a: Words, b: Words, shift: Words) -> Words;
    #[link_name = "llvm.fshl.v2i128"]
    fn fshl_v2i128(a: Pair128, b: Pair128, shift: Pair128) -> Pair128;
    #[link_name = "llvm.fshr.i8"]
    fn fshr_i8(a: u8, b: u8, shift: u8) -> u8;
    #[link_name = "llvm.fshr.i128"]
    fn fshr_i128(a: u128, b: u128, shift: u128) -> u128;
    #[link_name = "llvm.fshr.v4i32"]
    fn fshr_v4i32(a: Words, b: Words, shift: Words) -> Words;
    #[link_name = "llvm.fshr.v2i128"]
    fn fshr_v2i128(a: Pair128, b: Pair128, shift: Pair128) -> Pair128;
    #[link_name = "llvm.sadd.sat.v2i128"]
    fn signed_add_pair(x: Pair128, y: Pair128) -> Pair128;
    #[link_name = "llvm.ssub.sat.v2i128"]
    fn signed_sub_pair(x: Pair128, y: Pair128) -> Pair128;
    #[link_name = "llvm.uadd.sat.v2i128"]
    fn unsigned_add_pair(x: Pair128, y: Pair128) -> Pair128;
    #[link_name = "llvm.usub.sat.v2i128"]
    fn unsigned_sub_pair(x: Pair128, y: Pair128) -> Pair128;
    #[link_name = "llvm.smin.v2i128"]
    fn signed_min_pair(x: Pair128, y: Pair128) -> Pair128;
    #[link_name = "llvm.bswap.v2i128"]
    fn swap_pair(x: Pair128) -> Pair128;
    #[link_name = "llvm.ctlz.v2i128"]
    fn leading_pair(x: Pair128, poison: bool) -> Pair128;
    #[link_name = "llvm.abs.v2i128"]
    fn abs_pair(x: Pair128, poison: bool) -> Pair128;
    #[link_name = "llvm.bitreverse.v2i128"]
    fn reverse_pair(x: Pair128) -> Pair128;
    #[link_name = "llvm.ctpop.i32"]
    fn ctpop_i32(x: u32) -> u32;
    #[link_name = "llvm.ctpop.v4i32"]
    fn ctpop_v4i32(x: Words) -> Words;
    #[link_name = "llvm.bitreverse.i32"]
    fn bitreverse_i32(x: u32) -> u32;
    #[link_name = "llvm.bitreverse.v4i32"]
    fn bitreverse_v4i32(x: Words) -> Words;
    #[link_name = "llvm.bswap.i32"]
    fn bswap_i32(x: u32) -> u32;
    #[link_name = "llvm.bswap.v4i32"]
    fn bswap_v4i32(x: Words) -> Words;
    #[link_name = "llvm.abs.i32"]
    fn abs_i32(x: u32, poison: bool) -> u32;
    #[link_name = "llvm.abs.v4i32"]
    fn abs_v4i32(x: Words, poison: bool) -> Words;
    #[link_name = "llvm.smin.i32"]
    fn smin_i32(x: u32, y: u32) -> u32;
    #[link_name = "llvm.smin.v4i32"]
    fn smin_v4i32(x: Words, y: Words) -> Words;
    #[link_name = "llvm.smax.i32"]
    fn smax_i32(x: u32, y: u32) -> u32;
    #[link_name = "llvm.smax.v4i32"]
    fn smax_v4i32(x: Words, y: Words) -> Words;
    #[link_name = "llvm.umin.i32"]
    fn umin_i32(x: u32, y: u32) -> u32;
    #[link_name = "llvm.umin.v4i32"]
    fn umin_v4i32(x: Words, y: Words) -> Words;
    #[link_name = "llvm.umax.i32"]
    fn umax_i32(x: u32, y: u32) -> u32;
    #[link_name = "llvm.umax.v4i32"]
    fn umax_v4i32(x: Words, y: Words) -> Words;
    #[link_name = "llvm.sadd.sat.i64"]
    fn signed_add(x: i64, y: i64) -> i64;
    #[link_name = "llvm.ssub.sat.i64"]
    fn signed_sub(x: i64, y: i64) -> i64;
    #[link_name = "llvm.uadd.sat.i64"]
    fn unsigned_add(x: u64, y: u64) -> u64;
    #[link_name = "llvm.usub.sat.i64"]
    fn unsigned_sub(x: u64, y: u64) -> u64;
    #[link_name = "llvm.sadd.sat.v16i8"]
    fn signed_add_bytes(x: Bytes, y: Bytes) -> Bytes;
    #[link_name = "llvm.ssub.sat.v16i8"]
    fn signed_sub_bytes(x: Bytes, y: Bytes) -> Bytes;
    #[link_name = "llvm.uadd.sat.v16i8"]
    fn unsigned_add_bytes(x: Bytes, y: Bytes) -> Bytes;
    #[link_name = "llvm.usub.sat.v16i8"]
    fn unsigned_sub_bytes(x: Bytes, y: Bytes) -> Bytes;
    #[link_name = "llvm.ctlz.i64"]
    fn leading(x: u64, poison: bool) -> u64;
    #[link_name = "llvm.cttz.i64"]
    fn trailing(x: u64, poison: bool) -> u64;
    #[link_name = "llvm.ctlz.v4i32"]
    fn leading_words(x: Words, poison: bool) -> Words;
    #[link_name = "llvm.cttz.v4i32"]
    fn trailing_words(x: Words, poison: bool) -> Words;
    #[link_name = "llvm.x86.sse2.pslli.w"]
    fn left16(x: Half, count: i32) -> Half;
    #[link_name = "llvm.x86.sse2.psrli.w"]
    fn right16(x: Half, count: i32) -> Half;
    #[link_name = "llvm.x86.sse2.psrai.w"]
    fn signed16(x: Half, count: i32) -> Half;
    #[link_name = "llvm.x86.sse2.pslli.q"]
    fn left64(x: Wide, count: i32) -> Wide;
    #[link_name = "llvm.x86.sse2.psrli.q"]
    fn right64(x: Wide, count: i32) -> Wide;
    #[link_name = "llvm.x86.sse.movmsk.ps"]
    fn mask(x: Floats) -> i32;
    #[link_name = "llvm.x86.sse2.movmsk.pd"]
    fn mask_pd(x: Doubles) -> i32;
    #[link_name = "llvm.x86.sse2.pmovmskb.128"]
    fn mask_bytes(x: Bytes) -> i32;
    #[link_name = "llvm.x86.avx.movmsk.ps.256"]
    fn mask_ps256(x: EightFloats) -> i32;
    #[link_name = "llvm.x86.avx.movmsk.pd.256"]
    fn mask_pd256(x: FourDoubles) -> i32;
    #[link_name = "llvm.x86.avx2.pmovmskb"]
    fn mask_bytes256(x: Bytes256) -> i32;
    #[link_name = "llvm.x86.sse3.hsub.ps"]
    fn hsub(x: Floats, y: Floats) -> Floats;
    #[link_name = "llvm.x86.sse3.hadd.pd"]
    fn hadd_pd(x: Doubles, y: Doubles) -> Doubles;
    #[link_name = "llvm.x86.sse3.hsub.pd"]
    fn hsub_pd(x: Doubles, y: Doubles) -> Doubles;
    #[link_name = "llvm.x86.sse3.hadd.ps"]
    fn hadd(x: Floats, y: Floats) -> Floats;
    #[link_name = "llvm.x86.sse2.pslli.d"]
    fn shift(x: Words, count: i32) -> Words;
    #[link_name = "llvm.x86.sse2.psrli.d"]
    fn logical(x: Words, count: i32) -> Words;
    #[link_name = "llvm.x86.sse2.psrai.d"]
    fn arithmetic(x: Words, count: i32) -> Words;
}

macro_rules! blend {
    ($op:ident, $public:ident, $vector:ty, $word:ty, $n:literal) => {{
        let a = std::array::from_fn::<_, $n, _>(|i| i as $word);
        let b = a.map(|x| !x);
        let sign = (1 as $word) << (<$word>::BITS - 1);
        for start in 0..4 {
            let mask = black_box(std::array::from_fn::<_, $n, _>(|i| {
                [0, sign, sign - 1, <$word>::MAX][(i + start) % 4]
            }));
            let expected = std::array::from_fn::<_, $n, _>(|i| {
                if mask[i] & sign != 0 { b[i] } else { a[i] }
            });
            // SAFETY: The caller enables the ISA and both vector views match.
            unsafe {
                let direct = $op(
                    transmute::<[$word; $n], $vector>(a),
                    transmute::<[$word; $n], $vector>(b),
                    transmute::<[$word; $n], $vector>(mask),
                );
                let public = $public(transmute(a), transmute(b), transmute(mask));
                assert_eq!(transmute::<$vector, [$word; $n]>(direct), expected);
                assert_eq!(transmute::<_, [$word; $n]>(public), expected);
            }
        }
    }};
}

#[target_feature(enable = "sse4.1")]
fn blend128() {
    blend!(blend_bytes, _mm_blendv_epi8, Bytes, u8, 16);
    blend!(blend_ps, _mm_blendv_ps, Floats, u32, 4);
    blend!(blend_pd, _mm_blendv_pd, Doubles, u64, 2);
}

#[target_feature(enable = "avx")]
fn float_masks256() {
    // Each odd lane holds a NaN and each even lane holds a zero.
    // Only the sign bit contributes, including for negative zero.
    unsafe {
        for n in 0..256 {
            let x = EightFloats(black_box(std::array::from_fn(|i| {
                let bits = if i % 2 == 0 { 0 } else { 0x7fc0_1234 };
                f32::from_bits(bits | (((n as u32 >> i) & 1) << 31))
            })));
            let public = _mm256_movemask_ps(transmute::<EightFloats, __m256>(x));
            assert_eq!(mask_ps256(x), n);
            assert_eq!(mask_ps256(x), public);
        }
        for n in 0..16 {
            let x = FourDoubles(black_box(std::array::from_fn(|i| {
                let bits = if i % 2 == 0 { 0 } else { 0x7ff8_0000_0000_1234 };
                f64::from_bits(bits | (((n as u64 >> i) & 1) << 63))
            })));
            let public = _mm256_movemask_pd(transmute::<FourDoubles, __m256d>(x));
            assert_eq!(mask_pd256(x), n);
            assert_eq!(mask_pd256(x), public);
        }
    }
}

#[target_feature(enable = "avx2")]
fn byte_masks256() {
    for n in [0, 1, 0x8000_0000_u32, 0xaaaa_5555, u32::MAX] {
        let x = Bytes256(black_box(std::array::from_fn(|i| {
            if n & (1 << i) != 0 { 0x80 } else { 0x7f }
        })));
        unsafe {
            let public = _mm256_movemask_epi8(transmute::<Bytes256, __m256i>(x));
            assert_eq!(mask_bytes256(x), n as i32);
            assert_eq!(mask_bytes256(x), public);
        }
    }
}

#[target_feature(enable = "avx")]
fn blend256() {
    blend!(blend_ps256, _mm256_blendv_ps, EightFloats, u32, 8);
    blend!(blend_pd256, _mm256_blendv_pd, FourDoubles, u64, 4);
}

#[target_feature(enable = "avx2")]
fn blend256_bytes() {
    blend!(blend_bytes256, _mm256_blendv_epi8, Bytes256, u8, 32);
}

// Use offset-one addresses and compare raw bytes to preserve NaN payloads.
macro_rules! masked_io {
    ($load:ident, $store:ident, $vector:ty, $mask:ident, $word:ty, $n:literal) => {{
        #[repr(align(32))]
        struct Buffer([u8; 34]);
        let payload = std::array::from_fn::<_, $n, _>(|i| <$word>::MAX - i as $word);
        let width = size_of::<$word>();
        for bits in 0..1usize << $n {
            let mut buffer = Buffer([0x5a; 34]);
            let mut expected = buffer.0;
            let mut loaded = [0 as $word; $n];
            let mask = $mask(black_box(std::array::from_fn(|i| {
                if bits & (1 << i) == 0 {
                    <$word>::MAX >> 1
                } else {
                    let start = 1 + i * width;
                    expected[start..start + width].copy_from_slice(&payload[i].to_ne_bytes());
                    loaded[i] = payload[i];
                    1 << (<$word>::BITS - 1)
                }
            })));
            // SAFETY: The enclosing function enables the required ISA. All lanes
            // fit in the buffer and these instructions accept unaligned pointers.
            unsafe {
                let ptr = buffer.0.as_mut_ptr().add(1);
                $store(ptr, mask, transmute::<[$word; $n], $vector>(payload));
                assert_eq!(buffer.0, expected);
                let actual = transmute::<$vector, [$word; $n]>($load(ptr, mask));
                assert_eq!(actual, loaded);
            }
        }
    }};
}

#[target_feature(enable = "avx")]
fn float_masked_io() {
    masked_io!(load_ps, store_ps, Floats, Words, u32, 4);
    masked_io!(load_ps256, store_ps256, EightFloats, EightWords, u32, 8);
    masked_io!(load_pd, store_pd, Doubles, Wide, u64, 2);
    masked_io!(load_pd256, store_pd256, FourDoubles, FourWide, u64, 4);
}

#[target_feature(enable = "avx2")]
fn integer_masked_io() {
    masked_io!(load_d, store_d, Words, Words, u32, 4);
    masked_io!(load_d256, store_d256, EightWords, EightWords, u32, 8);
    masked_io!(load_q, store_q, Wide, Wide, u64, 2);
    masked_io!(load_q256, store_q256, FourWide, FourWide, u64, 4);
}

#[target_feature(enable = "sse4.1")]
fn integer_tests() {
    let a = Wide(black_box([0, 3]));
    let b = Wide(black_box([0, 1]));
    let c = Wide(black_box([1, 4]));
    // SAFETY: SSE4.1 is enabled. PTEST examines every bit in both lanes.
    unsafe {
        assert_eq!(ptestz(a, b), 0);
        assert_eq!(ptestz(a, c), 1);
        assert_eq!(ptestc(a, b), 1);
        assert_eq!(ptestc(b, a), 0);
        assert_eq!(ptestc(a, c), 0);
    }
}

#[target_feature(enable = "avx")]
fn vector_tests() {
    let a = FourWide(black_box([1, 2, 3, 4]));
    let b = FourWide(black_box([1, 2, 3, 0]));
    // SAFETY: AVX is enabled. VTESTPS/PD examine only the lane signs.
    unsafe {
        assert_eq!(ptestc256(a, b), 1);
        assert_eq!(ptestc256(b, a), 0);
        let x = Floats(black_box([1.0, -0.0, 2.0, 0.0]));
        let y = Floats(black_box([1.0, 0.0, 2.0, -1.0]));
        assert_eq!(vtestz_ps(x, y), 1);
        assert_eq!(vtestz_ps(x, x), 0);
        assert_eq!(vtestc_ps(x, y), 0);
        assert_eq!(vtestc_ps(x, x), 1);
        let p = Doubles(black_box([-0.0, 1.0]));
        let q = Doubles(black_box([1.0, 1.0]));
        assert_eq!(vtestz_pd(p, q), 1);
        assert_eq!(vtestz_pd(p, p), 0);
        assert_eq!(vtestc_pd(p, q), 1);
        assert_eq!(vtestc_pd(q, p), 0);
    }
}

// The legacy x86 horizontal names are used by core_arch and coresimd.
// Check the direct ABI and the stable stdarch operation against the same
// independent per-half result.
macro_rules! packed_horizontal {
    ($name:literal, $public:ident, $ty:ty, $lanes:literal, $a:expr, $b:expr, $expected:expr) => {{
        #[repr(simd)]
        struct V([$ty; $lanes]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.x86.", $name)]
            fn op(a: V, b: V) -> V;
        }
        let a: [$ty; $lanes] = black_box($a);
        let b: [$ty; $lanes] = black_box($b);
        // SAFETY: Each caller checks the CPU feature. The direct and
        // stdarch vectors have the same total width as these arrays.
        unsafe {
            let direct: [$ty; $lanes] = transmute(op(V(a), V(b)));
            let public: [$ty; $lanes] = transmute($public(transmute(a), transmute(b)));
            assert_eq!(direct, $expected, $name);
            assert_eq!(public, $expected, stringify!($public));
        }
    }};
}

#[target_feature(enable = "fma")]
fn alternating_fma() {
    macro_rules! check {
        ($suffix:literal, $public:ident, $ty:ty, $n:literal) => {{
            #[repr(simd)]
            struct V([$ty; $n]);
            unsafe extern "llvm-intrinsic" {
                #[link_name = concat!("llvm.x86.fma.vfmaddsub.", $suffix)]
                fn fused(a: V, b: V, c: V) -> V;
            }
            let eps = <$ty>::EPSILON;
            let max = <$ty>::MAX;
            // Even lanes subtract, odd lanes add. Rounding the product
            // first would lose the residual or overflow to infinity.
            for (a, b, c, expected) in [
                (1.0 + eps, 1.0 - eps, 1.0, -(eps * eps)),
                (max, 2.0, max, max),
                (-0.0, 2.0, 0.0, -0.0),
            ] {
                let x = black_box([a; $n]);
                let y = black_box([b; $n]);
                let z: [$ty; $n] = black_box(std::array::from_fn(|i| if i % 2 == 0 { c } else { -c }));
                // SAFETY: CPUID guards this function and all vector widths match.
                unsafe {
                    let direct: [$ty; $n] = transmute(fused(V(x), V(y), V(z)));
                    let public: [$ty; $n] = transmute($public(transmute(x), transmute(y), transmute(z)));
                    assert_eq!(direct.map(<$ty>::to_bits), [expected.to_bits(); $n], $suffix);
                    assert_eq!(public.map(<$ty>::to_bits), [expected.to_bits(); $n], stringify!($public));
                }
            }
        }};
    }
    check!("ps", _mm_fmaddsub_ps, f32, 4);
    check!("pd", _mm_fmaddsub_pd, f64, 2);
    check!("ps.256", _mm256_fmaddsub_ps, f32, 8);
    check!("pd.256", _mm256_fmaddsub_pd, f64, 4);
}

#[target_feature(enable = "sse3")]
fn alternating() {
    packed_horizontal!("sse3.addsub.ps", _mm_addsub_ps, f32, 4, [1., 2., 3., 4.], [5.; 4], [-4., 7., -2., 9.]);
    packed_horizontal!("sse3.addsub.pd", _mm_addsub_pd, f64, 2, [1., 2.], [5.; 2], [-4., 7.]);
}

#[target_feature(enable = "avx")]
fn horizontal_avx() {
    let x = [1., 2., 3., 4., 5., 6., 7., 8.];
    let y = [10., 20., 30., 40., 50., 60., 70., 80.];
    packed_horizontal!("avx.hadd.ps.256", _mm256_hadd_ps, f32, 8, x, y, [3., 7., 30., 70., 11., 15., 110., 150.]);
    packed_horizontal!("avx.hsub.ps.256", _mm256_hsub_ps, f32, 8, x, y, [-1., -1., -10., -10., -1., -1., -10., -10.]);
    packed_horizontal!("avx.addsub.ps.256", _mm256_addsub_ps, f32, 8, x, y, [-9., 22., -27., 44., -45., 66., -63., 88.]);
    let a = [1., 2., 3., 4.];
    let b = [10., 20., 30., 40.];
    packed_horizontal!("avx.hadd.pd.256", _mm256_hadd_pd, f64, 4, a, b, [3., 30., 7., 70.]);
    packed_horizontal!("avx.hsub.pd.256", _mm256_hsub_pd, f64, 4, a, b, [-1., -10., -1., -10.]);
    packed_horizontal!("avx.addsub.pd.256", _mm256_addsub_pd, f64, 4, a, b, [-9., 22., -27., 44.]);
}

macro_rules! integer_pairs {
    ($name:literal, $public:ident, $ty:ty, $lanes:literal, $op:ident) => {{
        let a: [$ty; $lanes] = std::array::from_fn(|i| match i % 4 {
            0 => <$ty>::MAX,
            2 => <$ty>::MIN,
            _ => i as $ty,
        });
        let b = a.map(|v| !v);
        let block = 16 / size_of::<$ty>();
        let expected: [$ty; $lanes] = std::array::from_fn(|i| {
            let src = if i % block < block / 2 { a } else { b };
            let j = (i / block) * block + (i % (block / 2)) * 2;
            src[j].$op(src[j + 1])
        });
        packed_horizontal!($name, $public, $ty, $lanes, a, b, expected);
    }};
}

#[target_feature(enable = "ssse3")]
fn horizontal_ssse3() {
    integer_pairs!("ssse3.phadd.w.128", _mm_hadd_epi16, i16, 8, wrapping_add);
    integer_pairs!("ssse3.phadd.d.128", _mm_hadd_epi32, i32, 4, wrapping_add);
    integer_pairs!("ssse3.phadd.sw.128", _mm_hadds_epi16, i16, 8, saturating_add);
    integer_pairs!("ssse3.phsub.w.128", _mm_hsub_epi16, i16, 8, wrapping_sub);
    integer_pairs!("ssse3.phsub.d.128", _mm_hsub_epi32, i32, 4, wrapping_sub);
    integer_pairs!("ssse3.phsub.sw.128", _mm_hsubs_epi16, i16, 8, saturating_sub);
}

#[target_feature(enable = "avx2")]
fn horizontal_avx2() {
    integer_pairs!("avx2.phadd.w", _mm256_hadd_epi16, i16, 16, wrapping_add);
    integer_pairs!("avx2.phadd.d", _mm256_hadd_epi32, i32, 8, wrapping_add);
    integer_pairs!("avx2.phadd.sw", _mm256_hadds_epi16, i16, 16, saturating_add);
    integer_pairs!("avx2.phsub.w", _mm256_hsub_epi16, i16, 16, wrapping_sub);
    integer_pairs!("avx2.phsub.d", _mm256_hsub_epi32, i32, 8, wrapping_sub);
    integer_pairs!("avx2.phsub.sw", _mm256_hsubs_epi16, i16, 16, saturating_sub);
}

#[target_feature(enable = "sse3")]
fn horizontal() {
    let a = Floats(black_box([1.0, 2.0, -1.0, -8.0]));
    let b = Floats(black_box([3.0, 4.0, 0.5, 5.0]));
    // SAFETY: SSE3 is enabled and each pair of views has matching lanes.
    unsafe {
        let direct: [f32; 4] = transmute(hadd(a, b));
        let public: [f32; 4] = transmute(_mm_hadd_ps(
            transmute::<Floats, __m128>(a),
            transmute::<Floats, __m128>(b),
        ));
        assert_eq!(direct, [3.0, -9.0, 7.0, 5.5]);
        assert_eq!(direct, public);
        let direct: [f32; 4] = transmute(hsub(a, b));
        let public: [f32; 4] = transmute(_mm_hsub_ps(
            transmute::<Floats, __m128>(a),
            transmute::<Floats, __m128>(b),
        ));
        assert_eq!(direct, [-1.0, 7.0, -1.0, -4.5]);
        assert_eq!(direct, public);

        let x = Doubles(black_box([1.5, 3.0]));
        let y = Doubles(black_box([-4.0, -0.5]));
        let a = transmute::<Doubles, __m128d>(x);
        let b = transmute::<Doubles, __m128d>(y);
        let sum: [f64; 2] = transmute(hadd_pd(x, y));
        let diff: [f64; 2] = transmute(hsub_pd(x, y));
        assert_eq!(sum, [4.5, -4.5]);
        assert_eq!(diff, [-1.5, -3.5]);
        assert_eq!(sum, transmute::<__m128d, [f64; 2]>(_mm_hadd_pd(a, b)));
        assert_eq!(diff, transmute::<__m128d, [f64; 2]>(_mm_hsub_pd(a, b)));
    }
}

// Extract a 128-bit window from a 256-bit concatenation one bit at a
// time. This avoids both a second funnel shift and shifts by 128.
fn window(high: u128, low: u128, start: u32) -> u128 {
    let mut result = 0u128;
    for out in 0..128 {
        let index = start + out;
        let word = if index < 128 { low } else { high };
        result |= ((word >> (index % 128)) & 1) << out;
    }
    result
}

fn check_funnel_shifts() {
    // SAFETY: these intrinsics accept every bit pattern for the count.
    unsafe {
        let (x, y) = black_box((0x93u8, 0x2du8));
        let pair = u16::from_be_bytes([x, y]);
        for k in 0..=u8::MAX {
            assert_eq!(fshl_i8(x, y, k), (pair >> (8 - k % 8)) as u8);
            assert_eq!(fshr_i8(x, y, k), (pair >> (k % 8)) as u8);
        }

        let x = black_box([0x8000_0001, 0x1234_5678, 0, u32::MAX]);
        let y = black_box([0x0123_4567, 0x9abc_def0, u32::MAX, 0]);
        for k in 0..64 {
            let counts = black_box([k, k + 32, u32::MAX - k, k + 1]);
            let (a, b, s) = (Words(x), Words(y), Words(counts));
            let l: [u32; 4] = transmute(fshl_v4i32(a, b, s));
            let r: [u32; 4] = transmute(fshr_v4i32(a, b, s));
            for i in 0..4 {
                let pair = (u64::from(x[i]) << 32) | u64::from(y[i]);
                let n = counts[i] % 32;
                assert_eq!(l[i], (pair >> (32 - n)) as u32);
                assert_eq!(r[i], (pair >> n) as u32);
            }
        }

        let x = black_box([0x8123_4567_89ab_cdef_0123_4567_89ab_cdefu128, 1 << 64]);
        let y = black_box([0x7654_3210_fedc_ba98_7654_3210_fedc_ba98u128, 1 << 63]);
        for k in (0..=256).chain([1 << 64, (1 << 127) + 65, u128::MAX]) {
            let counts = black_box([k, !k]);
            let (a, b, s) = (Pair128(x), Pair128(y), Pair128(counts));
            let l: [u128; 2] = transmute(fshl_v2i128(a, b, s));
            let r: [u128; 2] = transmute(fshr_v2i128(a, b, s));
            for i in 0..2 {
                let n = (counts[i] % 128) as u32;
                let left = window(x[i], y[i], 128 - n);
                let right = window(x[i], y[i], n);
                assert_eq!(l[i], left);
                assert_eq!(r[i], right);
                assert_eq!(fshl_i128(x[i], y[i], counts[i]), left);
                assert_eq!(fshr_i128(x[i], y[i], counts[i]), right);
            }
        }
    }
}

fn check_pair128() {
    let values = black_box([
        0,
        1,
        u128::from(u64::MAX),
        1 << 64,
        i128::MAX as u128,
        i128::MIN as u128,
        u128::MAX - 1,
        u128::MAX,
    ]);
    // SAFETY: both lanes are initialized. The poison flags are false
    // so zero and the signed minimum have defined results.
    unsafe {
        let lanes = |v| transmute::<Pair128, [u128; 2]>(v);
        // On little-endian x86, reverse the bytes within each 16-byte
        // lane, without exchanging lanes or just reversing each u64.
        let data = black_box(*b"abcdefghijklmnop0123456789ABCDEF");
        let pair = transmute::<[u8; 32], Pair128>(data);
        let bytes = transmute::<Pair128, [u8; 32]>(swap_pair(pair));
        assert_eq!(&bytes, b"ponmlkjihgfedcbaFEDCBA9876543210");

        for a in values {
            let x = [a, !a];
            let v = Pair128(x);
            assert_eq!(lanes(swap_pair(v)), x.map(u128::swap_bytes));
            assert_eq!(lanes(reverse_pair(v)), x.map(u128::reverse_bits));
            assert_eq!(
                lanes(leading_pair(v, false)),
                x.map(|n| u128::from(n.leading_zeros()))
            );
            assert_eq!(
                lanes(abs_pair(v, false)),
                x.map(|n| (n as i128).unsigned_abs())
            );
            for b in values {
                let y = [b, !b];
                let w = Pair128(y);
                let sa = lanes(signed_add_pair(v, w));
                let ss = lanes(signed_sub_pair(v, w));
                let ua = lanes(unsigned_add_pair(v, w));
                let us = lanes(unsigned_sub_pair(v, w));
                let min = lanes(signed_min_pair(v, w));
                for i in 0..2 {
                    assert_eq!(ua[i], x[i].saturating_add(y[i]));
                    assert_eq!(us[i], x[i].saturating_sub(y[i]));
                    let (left, right) = (x[i] as i128, y[i] as i128);
                    assert_eq!(sa[i] as i128, left.saturating_add(right));
                    assert_eq!(ss[i] as i128, left.saturating_sub(right));
                    assert_eq!(min[i] as i128, left.min(right));
                }
            }
        }
    }
}

fn check_bit_operations() {
    let values = black_box([0, 1, 1 << 31, 0x7fff_ffff, u32::MAX, 0x1234_5678]);
    // SAFETY: the only call with the poison flag set excludes signed MIN.
    unsafe {
        for x in values {
            assert_eq!(ctpop_i32(x), x.count_ones());
            assert_eq!(bitreverse_i32(x), x.reverse_bits());
            assert_eq!(bswap_i32(x), x.swap_bytes());
            assert_eq!(abs_i32(x, false), (x as i32).unsigned_abs());
            if x != 1 << 31 {
                assert_eq!(abs_i32(x, true), (x as i32).unsigned_abs());
            }
            for y in values {
                assert_eq!(smin_i32(x, y), (x as i32).min(y as i32) as u32);
                assert_eq!(smax_i32(x, y), (x as i32).max(y as i32) as u32);
                assert_eq!(umin_i32(x, y), x.min(y));
                assert_eq!(umax_i32(x, y), x.max(y));
            }
        }

        let lanes = |words| transmute::<Words, [u32; 4]>(words);
        for bit in 0..32 {
            let x = black_box([1u32 << bit, 0, 0x8000_0000, 0x8765_4321]);
            let y = black_box([u32::MAX, 0x8000_0000, 0x7fff_ffff, 1u32 << bit]);
            let (a, b) = (Words(x), Words(y));
            assert_eq!(lanes(ctpop_v4i32(a)), x.map(u32::count_ones));
            assert_eq!(lanes(bitreverse_v4i32(a)), x.map(u32::reverse_bits));
            assert_eq!(lanes(bswap_v4i32(a)), x.map(u32::swap_bytes));
            assert_eq!(lanes(abs_v4i32(a, false)), x.map(|v| (v as i32).unsigned_abs()));
            let small = lanes(smin_v4i32(a, b));
            let large = lanes(smax_v4i32(a, b));
            let unsigned_small = lanes(umin_v4i32(a, b));
            let unsigned_large = lanes(umax_v4i32(a, b));
            for i in 0..4 {
                assert_eq!(small[i], (x[i] as i32).min(y[i] as i32) as u32);
                assert_eq!(large[i], (x[i] as i32).max(y[i] as i32) as u32);
                assert_eq!(unsigned_small[i], x[i].min(y[i]));
                assert_eq!(unsigned_large[i], x[i].max(y[i]));
            }
        }
    }
}

fn check_saturation() {
    // The vector declarations deliberately share an unsigned representation
    // to check that the intrinsic name determines signedness.
    let values = black_box([i64::MIN, -2, -1, 0, 1, 2, i64::MAX]);
    unsafe {
        for x in values {
            for y in values {
                assert_eq!(signed_add(x, y), x.saturating_add(y));
                assert_eq!(signed_sub(x, y), x.saturating_sub(y));
                let (x, y) = (x as u64, y as u64);
                assert_eq!(unsigned_add(x, y), x.saturating_add(y));
                assert_eq!(unsigned_sub(x, y), x.saturating_sub(y));
            }
        }
        // Cover every pair of byte inputs, including both signed limits.
        for x in 0..=u8::MAX {
            let a = Bytes(black_box([x; 16]));
            for base in (0..=u8::MAX).step_by(16) {
                let lanes = black_box(std::array::from_fn(|i| base + i as u8));
                let b = Bytes(lanes);
                let sa: [i8; 16] = transmute(signed_add_bytes(a, b));
                let ss: [i8; 16] = transmute(signed_sub_bytes(a, b));
                let ua: [u8; 16] = transmute(unsigned_add_bytes(a, b));
                let us: [u8; 16] = transmute(unsigned_sub_bytes(a, b));
                assert_eq!(sa, lanes.map(|y| (x as i8).saturating_add(y as i8)));
                assert_eq!(ss, lanes.map(|y| (x as i8).saturating_sub(y as i8)));
                assert_eq!(ua, lanes.map(|y| x.saturating_add(y)));
                assert_eq!(us, lanes.map(|y| x.saturating_sub(y)));
            }
        }
    }
}

fn check_zero_counts() {
    // SAFETY: true is used only for nonzero values, including every lane.
    unsafe {
        for x in black_box([0, 1, 0x8100, 1 << 63, u64::MAX]) {
            assert_eq!(leading(x, false), u64::from(x.leading_zeros()));
            assert_eq!(trailing(x, false), u64::from(x.trailing_zeros()));
            if x != 0 {
                assert_eq!(leading(x, true), u64::from(x.leading_zeros()));
                assert_eq!(trailing(x, true), u64::from(x.trailing_zeros()));
            }
        }
        for i in 0..32 {
            let x = black_box([0, 1u32 << i, u32::MAX, 0x0010_8000]);
            let left: [u32; 4] = transmute(leading_words(Words(x), false));
            let right: [u32; 4] = transmute(trailing_words(Words(x), false));
            assert_eq!(left, x.map(u32::leading_zeros));
            assert_eq!(right, x.map(u32::trailing_zeros));
            let y = black_box(x.map(|v| v.max(1)));
            let left: [u32; 4] = transmute(leading_words(Words(y), true));
            let right: [u32; 4] = transmute(trailing_words(Words(y), true));
            assert_eq!(left, y.map(u32::leading_zeros));
            assert_eq!(right, y.map(u32::trailing_zeros));
        }
    }
}

macro_rules! check_conversion {
    ($name:literal, $public:ident, $src:ty, $n:literal, $dst:ty, $m:literal, $x:expr, $want:expr) => {{
        #[repr(simd)]
        struct Input([$src; $n]);
        #[repr(simd)]
        struct Output([$dst; $m]);
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.x86.", $name)]
            fn convert(x: Input) -> Output;
        }
        let x: [$src; $n] = black_box($x);
        let expected: [$dst; $m] = $want;
        // SAFETY: The caller enables the required feature. Each array
        // matches its own vector width, including narrowing conversions.
        unsafe {
            let direct: [$dst; $m] = transmute(convert(Input(x)));
            let public: [$dst; $m] = transmute($public(transmute(x)));
            let bits = expected.map(<$dst>::to_bits);
            assert_eq!(direct.map(<$dst>::to_bits), bits, $name);
            assert_eq!(public.map(<$dst>::to_bits), bits, stringify!($public));
        }
    }};
}

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.x86.sse.cvtsi2ss"]
    fn i32_ss(a: Floats, b: i32) -> Floats;
    #[link_name = "llvm.x86.sse.cvtsi642ss"]
    fn i64_ss(a: Floats, b: i64) -> Floats;
    #[link_name = "llvm.x86.sse2.cvtsi2sd"]
    fn i32_sd(a: Doubles, b: i32) -> Doubles;
    #[link_name = "llvm.x86.sse2.cvtsi642sd"]
    fn i64_sd(a: Doubles, b: i64) -> Doubles;
    #[link_name = "llvm.x86.sse2.cvtss2sd"]
    fn ss_sd(a: Doubles, b: Floats) -> Doubles;
    #[link_name = "llvm.x86.sse2.cvtsd2ss"]
    fn sd_ss(a: Floats, b: Doubles) -> Floats;
    #[link_name = "llvm.x86.sse41.round.ss"]
    fn round_ss(a: Floats, b: Floats, mode: i32) -> Floats;
    #[link_name = "llvm.x86.sse41.round.sd"]
    fn round_sd(a: Doubles, b: Doubles, mode: i32) -> Doubles;
    #[link_name = "llvm.x86.sse41.round.ps"]
    fn round_ps(a: Floats, mode: i32) -> Floats;
    #[link_name = "llvm.x86.sse41.round.pd"]
    fn round_pd(a: Doubles, mode: i32) -> Doubles;
    #[link_name = "llvm.x86.avx.round.ps.256"]
    fn round8(a: EightFloats, mode: i32) -> EightFloats;
    #[link_name = "llvm.x86.avx.round.pd.256"]
    fn round4(a: FourDoubles, mode: i32) -> FourDoubles;
}

fn scalar_conversions() {
    // Conversion quiets a signaling NaN in lane zero. Copied high
    // lanes retain all their bits, including the signaling bit.
    let sn = f32::from_bits(0xff80_0123);
    let dn = f64::from_bits(0xfff0_0024_6000_0000);
    let a = Floats(black_box([sn, -0., sn, 1.]));
    let b = Doubles(black_box([dn, dn]));
    // SAFETY: SSE2 is baseline on x86-64. These are 128-bit views.
    unsafe {
        let check_ss = |v: Floats, low: u32| {
            let bits: [u32; 4] = transmute(v);
            assert_eq!(
                bits,
                [low, (-0.0f32).to_bits(), sn.to_bits(), 1f32.to_bits()]
            );
        };
        let check_sd = |v: Doubles, low: u64| {
            let bits: [u64; 2] = transmute(v);
            assert_eq!(bits, [low, dn.to_bits()]);
        };
        check_ss(
            i32_ss(a, black_box(-16_777_219)),
            (-16_777_220f32).to_bits(),
        );
        check_ss(
            i64_ss(a, black_box(1 << 40)),
            1_099_511_627_776f32.to_bits(),
        );
        check_sd(
            i32_sd(b, black_box(i32::MIN)),
            (-2_147_483_648f64).to_bits(),
        );
        check_sd(
            i64_sd(b, black_box(-(1 << 53) - 1)),
            (-9_007_199_254_740_992f64).to_bits(),
        );
        check_sd(ss_sd(b, a), 0xfff8_0024_6000_0000);
        check_ss(sd_ss(a, b), 0xffc0_0123);
        if is_x86_feature_detected!("sse4.1") {
            scalar_rounding(a, b);
        }
    }
}

#[target_feature(enable = "sse4.1")]
fn scalar_rounding(a: Floats, b: Doubles) {
    // SAFETY: Feature checked by caller. Compare raw bits for NaN and signed zero.
    unsafe {
        let x: [u32; 4] = transmute(round_ss(a, Floats([-0.5, 0., 0., 0.]), 8));
        assert_eq!(x, [0x8000_0000, 0x8000_0000, 0xff80_0123, 0x3f80_0000]);
        let y: [u64; 2] = transmute(round_sd(b, b, 11));
        assert_eq!(y, [0xfff8_0024_6000_0000, 0xfff0_0024_6000_0000]);
        let x: [u32; 4] = transmute(round_ps(a, 9));
        assert_eq!(x, [0xffc0_0123, 0x8000_0000, 0xffc0_0123, 0x3f80_0000]);
        let y: [f64; 2] = transmute(round_pd(Doubles([-1.25, 1.25]), 10));
        assert_eq!(y, [-1., 2.]);
    }
}

#[target_feature(enable = "avx")]
fn packed_rounding() {
    let a = EightFloats(black_box([
        0.5,
        1.5,
        -0.5,
        2.5,
        -1.5,
        3.5,
        4.5,
        f32::from_bits(0x7f80_0012),
    ]));
    let b = FourDoubles(black_box([
        -1.9,
        -0.1,
        1.9,
        f64::from_bits(0x7ff0_0000_0000_0021),
    ]));
    // SAFETY: AVX checked by caller. Both operands are 256 bits.
    unsafe {
        let x: [u32; 8] = transmute(round8(a, 8));
        assert_eq!(
            x,
            [
                0,
                0x4000_0000,
                0x8000_0000,
                0x4000_0000,
                0xc000_0000,
                0x4080_0000,
                0x4080_0000,
                0x7fc0_0012
            ]
        );
        let y: [u64; 4] = transmute(round4(b, 11));
        assert_eq!(
            y,
            [
                (-1f64).to_bits(),
                (-0f64).to_bits(),
                1f64.to_bits(),
                0x7ff8_0000_0000_0021
            ]
        );
    }
}

fn packed_sse2() {
    check_conversion!(
        "sse2.cvtdq2ps", _mm_cvtepi32_ps, i32, 4, f32, 4,
        [16_777_217, -16_777_217, 16_777_219, -16_777_219],
        [16_777_216., -16_777_216., 16_777_220., -16_777_220.]
    );
    check_conversion!(
        "sse2.cvtdq2pd", _mm_cvtepi32_pd, i32, 4, f64, 2,
        [i32::MIN, i32::MAX, -5, 7],
        [-2_147_483_648., 2_147_483_647.]
    );
    check_conversion!(
        "sse2.cvtps2pd", _mm_cvtps_pd, f32, 4, f64, 2,
        [-0., f32::from_bits(1), f32::INFINITY, -1.],
        [-0., f64::from_bits((1023 - 149) << 52)]
    );
    check_conversion!(
        "sse2.cvtpd2ps", _mm_cvtpd_ps, f64, 2, f32, 4,
        [-0., f64::MAX],
        [-0., f32::INFINITY, 0., 0.]
    );
}

#[target_feature(enable = "avx")]
fn packed_avx() {
    check_conversion!(
        "avx.cvtdq2.ps.256", _mm256_cvtepi32_ps, i32, 8, f32, 8,
        [i32::MIN, i32::MAX, -5, 7, 16_777_217, -16_777_219, 0, 1],
        [-2_147_483_648., 2_147_483_648., -5., 7., 16_777_216., -16_777_220., 0., 1.]
    );
    check_conversion!(
        "avx.cvtdq2.pd.256", _mm256_cvtepi32_pd, i32, 4, f64, 4,
        [i32::MIN, i32::MAX, 16_777_217, -16_777_219],
        [-2_147_483_648., 2_147_483_647., 16_777_217., -16_777_219.]
    );
    let tiny = f64::from_bits((1023 - 149) << 52);
    check_conversion!(
        "avx.cvt.ps2.pd.256", _mm256_cvtps_pd, f32, 4, f64, 4,
        [-0., f32::from_bits(1), -f32::from_bits(1), 3.25],
        [-0., tiny, -tiny, 3.25]
    );
    let mid = 1.0f64 + f64::from(f32::EPSILON) * 0.5;
    let above = f64::from_bits(mid.to_bits() + 1);
    let next = f32::from_bits(0x3f80_0001);
    check_conversion!(
        "avx.cvt.pd2.ps.256", _mm256_cvtpd_ps, f64, 4, f32, 4,
        [mid, above, -mid, -above],
        [1., next, -1., -next]
    );
}

fn main() {
    scalar_conversions();
    packed_sse2();
    check_funnel_shifts();
    check_pair128();
    check_bit_operations();
    check_saturation();
    check_zero_counts();
    // SAFETY: SSE2 is baseline on x86-64. Each vector view has 128 bits.
    unsafe {
        for n in 0..16 {
            let input = Floats(black_box(std::array::from_fn(|i| {
                if n & (1 << i) != 0 { -0.0 } else { 0.0 }
            })));
            assert_eq!(mask(input), n);
            assert_eq!(
                mask(input),
                _mm_movemask_ps(transmute::<Floats, __m128>(input))
            );
        }
        for n in 0..4 {
            let input = Doubles(black_box(std::array::from_fn(|i| {
                if n & (1 << i) != 0 { -0.0 } else { 0.0 }
            })));
            assert_eq!(mask_pd(input), n);
            let public = _mm_movemask_pd(transmute::<Doubles, __m128d>(input));
            assert_eq!(mask_pd(input), public);
        }
        for n in [0, 1, 0x8000, 0x5aa5, 0xffff] {
            let input = Bytes(black_box(std::array::from_fn(|i| {
                if n & (1 << i) != 0 { 0x80 } else { 0x7f }
            })));
            assert_eq!(mask_bytes(input), n);
            let public = _mm_movemask_epi8(transmute::<Bytes, __m128i>(input));
            assert_eq!(mask_bytes(input), public);
        }
        let x = black_box([0, 1, 0x8000_0001, u32::MAX]);
        let h = black_box([0, 1, 2, 7, 0x7fff, 0x8000, 0x8001, u16::MAX]);
        let q = black_box([0x8000_0000_0000_0001, u64::MAX]);
        let counts = [-1, 0, 1, 7, 15, 16, 31, 32, 63, 64, 255, 256, 257, i32::MAX];
        for count in black_box(counts) {
            let n = count as u32;
            let hl: [u16; 8] = transmute(left16(Half(h), count));
            let hr: [u16; 8] = transmute(right16(Half(h), count));
            let hs: [i16; 8] = transmute(signed16(Half(h), count));
            assert_eq!(hl, h.map(|v| v.checked_shl(n).unwrap_or(0)));
            assert_eq!(hr, h.map(|v| v.checked_shr(n).unwrap_or(0)));
            assert_eq!(hs, h.map(|v| (v as i16) >> n.min(15)));
            let ql: [u64; 2] = transmute(left64(Wide(q), count));
            let qr: [u64; 2] = transmute(right64(Wide(q), count));
            assert_eq!(ql, q.map(|v| v.checked_shl(n).unwrap_or(0)));
            assert_eq!(qr, q.map(|v| v.checked_shr(n).unwrap_or(0)));
            let got: [u32; 4] = transmute(shift(Words(x), count));
            assert_eq!(got, x.map(|v| v.checked_shl(count as u32).unwrap_or(0)));
            let unsigned: [u32; 4] = transmute(logical(Words(x), count));
            assert_eq!(unsigned, x.map(|v| v.checked_shr(count as u32).unwrap_or(0)));
            let signed: [i32; 4] = transmute(arithmetic(Words(x), count));
            assert_eq!(signed, x.map(|v| (v as i32) >> (count as u32).min(31)));
        }
        let direct: [u32; 4] = transmute(shift(Words(x), 7));
        let public: [u32; 4] = transmute(_mm_slli_epi32::<7>(transmute::<[u32; 4], __m128i>(x)));
        assert_eq!(direct, public);
        if is_x86_feature_detected!("sse4.1") {
            integer_tests();
            blend128();
        }
        if is_x86_feature_detected!("avx") {
            packed_rounding();
            packed_avx();
            horizontal_avx();
            vector_tests();
            float_masks256();
            blend256();
            float_masked_io();
        }
        if is_x86_feature_detected!("avx2") {
            horizontal_avx2();
            integer_masked_io();
            byte_masks256();
            blend256_bytes();
        }
        if is_x86_feature_detected!("fma") {
            alternating_fma();
        }
        if is_x86_feature_detected!("ssse3") {
            horizontal_ssse3();
        }
        if is_x86_feature_detected!("sse3") {
            alternating();
            horizontal();
        }
    }
}
