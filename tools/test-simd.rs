//! Compare the staged x86 SIMD lowerings against scalar Rust.
use std::arch::x86_64::*;
use std::array::from_fn;
use std::hint::black_box;
use std::mem::transmute;

// SAFETY: Within these macros the array and vector types contain only integers
// of the same total bit width. Each caller enables the required CPU features.
macro_rules! sign {
    ($vector:ty, $ty:ty, $n:expr, $op:ident) => {{
        let a: [$ty; $n] = black_box(from_fn(|i| [<$ty>::MIN, -3, 7, -1][i % 4]));
        let b: [$ty; $n] = black_box(from_fn(|i| [-1, 0, 1, <$ty>::MIN][i % 4]));
        let x: $vector = unsafe { transmute(a) };
        let y: $vector = unsafe { transmute(b) };
        let got: [$ty; $n] = unsafe { transmute($op(x, y)) };
        assert_eq!(got, from_fn(|i| a[i].wrapping_mul(b[i].signum())));
    }};
}

macro_rules! shifts {
    ($vector:ty, $ty:ty, $n:expr, $left:ident, $right:ident $(, $arithmetic:ident)?) => {{
        let a: [$ty; $n] = black_box(from_fn(|i| [-3, <$ty>::MAX, <$ty>::MIN, 9][i % 4]));
        let x: $vector = unsafe { transmute(a) };
        let bits = <$ty>::BITS as u64;
        for c in black_box([0, 1, bits - 1, bits, bits + 1, 1 << 32, u64::MAX]) {
            let y: __m128i = unsafe { transmute([c, u64::MAX]) };
            let l: [$ty; $n] = unsafe { transmute($left(x, y)) };
            let r: [$ty; $n] = unsafe { transmute($right(x, y)) };
            assert_eq!(l, a.map(|v| if c < bits { v << c } else { 0 }));
            assert_eq!(r, a.map(|v| (if c < bits { v.cast_unsigned() >> c } else { 0 }) as $ty));
            $(
                let s: [$ty; $n] = unsafe { transmute($arithmetic(x, y)) };
                assert_eq!(s, a.map(|v| v >> c.min(bits - 1)));
            )?
        }
    }};
}

macro_rules! variable {
    ($vector:ty, $ty:ty, $n:expr, $left:ident, $right:ident $(, $arithmetic:ident)?) => {{
        let a: [$ty; $n] = black_box(from_fn(|i| [-3, <$ty>::MAX, <$ty>::MIN, 9][i % 4]));
        let x: $vector = unsafe { transmute(a) };
        let bits = <$ty>::BITS as $ty;
        let counts = [0, 1, bits - 1, bits, bits + 1, -1];
        for offset in 0..counts.len() {
            let c: [$ty; $n] = black_box(from_fn(|i| counts[(i + offset) % counts.len()]));
            let y: $vector = unsafe { transmute(c) };
            let l: [$ty; $n] = unsafe { transmute($left(x, y)) };
            let r: [$ty; $n] = unsafe { transmute($right(x, y)) };
            assert_eq!(l, from_fn(|i| if (0..bits).contains(&c[i]) { a[i] << c[i] } else { 0 }));
            assert_eq!(r, from_fn(|i| if (0..bits).contains(&c[i]) { (a[i].cast_unsigned() >> c[i]) as $ty } else { 0 }));
            $(
                let s: [$ty; $n] = unsafe { transmute($arithmetic(x, y)) };
                assert_eq!(s, from_fn(|i| a[i] >> c[i].cast_unsigned().min(<$ty>::BITS - 1)));
            )?
        }
    }};
}

// SAFETY: Each invocation uses matching integer, float and vector widths.
macro_rules! extrema {
    ($vec:ty, $float:ty, $bits:ty, $n:expr, $count:expr, $min:ident, $max:ident) => {{
        let cases: [($float, $float); 6] = [
            (-0.0, 0.0),
            (0.0, -0.0),
            (<$float>::NAN, 1.0),
            (2.0, <$float>::NAN),
            (3.0, -2.0),
            (-4.0, 5.0),
        ];
        for offset in 0..cases.len() {
            let a: [$float; $n] = black_box(from_fn(|i| cases[(offset + i) % cases.len()].0));
            let b: [$float; $n] = black_box(from_fn(|i| cases[(offset + i) % cases.len()].1));
            let x: $vec = unsafe { transmute(a) };
            let y: $vec = unsafe { transmute(b) };
            let min: [$bits; $n] = unsafe { transmute($min(x, y)) };
            let max: [$bits; $n] = unsafe { transmute($max(x, y)) };
            for i in 0..$n {
                assert_eq!(
                    min[i],
                    if i >= $count || a[i] < b[i] {
                        a[i]
                    } else {
                        b[i]
                    }
                    .to_bits()
                );
                assert_eq!(
                    max[i],
                    if i >= $count || a[i] > b[i] {
                        a[i]
                    } else {
                        b[i]
                    }
                    .to_bits()
                );
            }
        }
    }};
}

fn sad(a: &[u8], b: &[u8], control: usize) -> [u16; 8] {
    let fixed = &b[(control & 3) * 4..];
    from_fn(|i| {
        let sliding = &a[(control & 4) + i..];
        (0..4).map(|j| sliding[j].abs_diff(fixed[j]) as u16).sum()
    })
}

#[target_feature(enable = "sse4.1")]
fn sse41() {
    // SAFETY: Each array is exactly 128 bits.
    unsafe {
        let a = black_box([65535u16, 32768, 9, 8, 7, 7, 12, 17]);
        let x: __m128i = transmute(a);
        let pos: [u16; 8] = transmute(_mm_minpos_epu16(x));
        assert_eq!(pos, [7, 4, 0, 0, 0, 0, 0, 0]);
        let mask = _mm_set1_epi32(3);
        assert_eq!(_mm_testnzc_si128(x, mask), 1);
        assert_eq!(_mm_testnzc_si128(x, x), 0);
        let b = black_box([255u8, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]);
        let y: __m128i = transmute(b);
        let sums: [u16; 8] = transmute(_mm_mpsadbw_epu8::<6>(x, y));
        let bytes: [u8; 16] = transmute(a);
        assert_eq!(sums, sad(&bytes, &b, 6));
    }
}

// Compare every immediate mask against scalar ordering, including the
// complementary and signaling forms. Floating point exceptions stay masked.
fn predicate(n: usize, x: f64, y: f64) -> bool {
    let unordered = x.is_nan() || y.is_nan();
    match n & 15 {
        0 => x == y,
        1 => x < y,
        2 => x <= y,
        3 => unordered,
        4 => x != y,
        5 => unordered || x >= y,
        6 => unordered || x > y,
        7 => !unordered,
        8 => unordered || x == y,
        9 => unordered || x < y,
        10 => unordered || x <= y,
        11 => false,
        12 => !unordered && x != y,
        13 => x >= y,
        14 => x > y,
        15 => true,
        _ => unreachable!(),
    }
}

macro_rules! compare {
    ($op:ident, $vec:ty, $float:ty, $bits:ty, $n:expr, $active:expr) => {{
        let pairs: [($float, $float); 8] = [
            (0., -0.),
            (-0., 0.),
            (-2., 1.),
            (1., -2.),
            (<$float>::NAN, 0.),
            (0., <$float>::NAN),
            (<$float>::INFINITY, <$float>::INFINITY),
            (<$float>::NEG_INFINITY, 1.),
        ];
        let operations: [unsafe fn($vec, $vec) -> $vec; 32] = [
            $op::<0>, $op::<1>, $op::<2>, $op::<3>, $op::<4>, $op::<5>, $op::<6>, $op::<7>,
            $op::<8>, $op::<9>, $op::<10>, $op::<11>, $op::<12>, $op::<13>, $op::<14>, $op::<15>,
            $op::<16>, $op::<17>, $op::<18>, $op::<19>, $op::<20>, $op::<21>, $op::<22>, $op::<23>,
            $op::<24>, $op::<25>, $op::<26>, $op::<27>, $op::<28>, $op::<29>, $op::<30>, $op::<31>,
        ];
        for offset in 0..pairs.len() {
            let a: [$float; $n] = black_box(from_fn(|i| pairs[(i + offset) % pairs.len()].0));
            let b: [$float; $n] = black_box(from_fn(|i| pairs[(i + offset) % pairs.len()].1));
            // SAFETY: Called only with AVX enabled and matching vector widths.
            let x: $vec = unsafe { transmute(a) };
            let y: $vec = unsafe { transmute(b) };
            for (n, op) in operations.iter().enumerate() {
                let got: [$bits; $n] = unsafe { transmute(op(x, y)) };
                for i in 0..$n {
                    let want = if i >= $active {
                        a[i].to_bits()
                    } else if predicate(n, f64::from(a[i]), f64::from(b[i])) {
                        <$bits>::MAX
                    } else {
                        0
                    };
                    assert_eq!(got[i], want, "{} predicate {n}, lane {i}", stringify!($op));
                }
            }
        }
    }};
}

#[target_feature(enable = "avx")]
fn avx() {
    compare!(_mm_cmp_ps, __m128, f32, u32, 4, 4);
    compare!(_mm_cmp_ss, __m128, f32, u32, 4, 1);
    compare!(_mm_cmp_pd, __m128d, f64, u64, 2, 2);
    compare!(_mm_cmp_sd, __m128d, f64, u64, 2, 1);
    compare!(_mm256_cmp_ps, __m256, f32, u32, 8, 8);
    compare!(_mm256_cmp_pd, __m256d, f64, u64, 4, 4);
    extrema!(__m256, f32, u32, 8, 8, _mm256_min_ps, _mm256_max_ps);
    extrema!(__m256d, f64, u64, 4, 4, _mm256_min_pd, _mm256_max_pd);
    // SAFETY: All arrays match the size of the vector in the transmute.
    unsafe {
        let floats = black_box([0u32, 1, 2, 3, 4, 5, 6, 7]);
        let doubles = black_box([0u64, 1, 2, 3]);
        let indices = black_box([3u32, 6, 1, 0, 0, 2, 1, u32::MAX]);
        let pairs = black_box([2u64, 1, 3, u64::MAX]);
        let f: __m256 = transmute(floats);
        let d: __m256d = transmute(doubles);
        let fi: __m256i = transmute(indices);
        let di: __m256i = transmute(pairs);
        let f8: [u32; 8] = transmute(_mm256_permutevar_ps(f, fi));
        let d4: [u64; 4] = transmute(_mm256_permutevar_pd(d, di));
        assert_eq!(f8, [3, 2, 1, 0, 4, 6, 5, 7]);
        assert_eq!(d4, [1, 0, 3, 3]);
        let f4: [u32; 4] = transmute(_mm_permutevar_ps(
            _mm256_castps256_ps128(f),
            _mm256_castsi256_si128(fi),
        ));
        let d2: [u64; 2] = transmute(_mm_permutevar_pd(
            _mm256_castpd256_pd128(d),
            _mm256_castsi256_si128(di),
        ));
        assert_eq!(f4, [3, 2, 1, 0]);
        assert_eq!(d2, [1, 0]);
        assert_eq!(_mm256_testnzc_si256(fi, di), 1);
        assert_eq!(_mm256_testnzc_si256(fi, fi), 0);

        let x = _mm256_setr_ps(-1., 1., 1., 1., 1., 1., 1., 1.);
        let y = _mm256_set1_ps(-1.);
        let z = _mm256_set1_ps(1.);
        assert_eq!(_mm256_testz_ps(x, z), 1);
        assert_eq!(_mm256_testc_ps(x, y), 0);
        assert_eq!(_mm256_testnzc_ps(x, y), 1);
        assert_eq!(_mm256_testnzc_ps(x, z), 0);
        assert_eq!(
            _mm_testnzc_ps(_mm256_castps256_ps128(x), _mm256_castps256_ps128(y)),
            1
        );
        let x = _mm256_setr_pd(-1., 1., 1., 1.);
        let y = _mm256_set1_pd(-1.);
        let z = _mm256_set1_pd(1.);
        assert_eq!(_mm256_testz_pd(x, y), 0);
        assert_eq!(_mm256_testc_pd(y, x), 1);
        assert_eq!(_mm256_testnzc_pd(x, y), 1);
        assert_eq!(_mm256_testnzc_pd(x, z), 0);
        assert_eq!(
            _mm_testnzc_pd(_mm256_castpd256_pd128(x), _mm256_castpd256_pd128(y)),
            1
        );
    }
}

#[target_feature(enable = "sse2")]
fn sse2() {
    extrema!(__m128, f32, u32, 4, 4, _mm_min_ps, _mm_max_ps);
    extrema!(__m128, f32, u32, 4, 1, _mm_min_ss, _mm_max_ss);
    extrema!(__m128d, f64, u64, 2, 2, _mm_min_pd, _mm_max_pd);
    extrema!(__m128d, f64, u64, 2, 1, _mm_min_sd, _mm_max_sd);
    shifts!(__m128i, i16, 8, _mm_sll_epi16, _mm_srl_epi16, _mm_sra_epi16);
    shifts!(__m128i, i32, 4, _mm_sll_epi32, _mm_srl_epi32, _mm_sra_epi32);
    shifts!(__m128i, i64, 2, _mm_sll_epi64, _mm_srl_epi64);
}

#[target_feature(enable = "ssse3")]
fn ssse3() {
    sign!(__m128i, i8, 16, _mm_sign_epi8);
    sign!(__m128i, i16, 8, _mm_sign_epi16);
    sign!(__m128i, i32, 4, _mm_sign_epi32);
}

#[target_feature(enable = "avx2")]
fn avx2() {
    sign!(__m256i, i8, 32, _mm256_sign_epi8);
    sign!(__m256i, i16, 16, _mm256_sign_epi16);
    sign!(__m256i, i32, 8, _mm256_sign_epi32);
    shifts!(
        __m256i,
        i16,
        16,
        _mm256_sll_epi16,
        _mm256_srl_epi16,
        _mm256_sra_epi16
    );
    shifts!(
        __m256i,
        i32,
        8,
        _mm256_sll_epi32,
        _mm256_srl_epi32,
        _mm256_sra_epi32
    );
    shifts!(__m256i, i64, 4, _mm256_sll_epi64, _mm256_srl_epi64);
    variable!(
        __m128i,
        i32,
        4,
        _mm_sllv_epi32,
        _mm_srlv_epi32,
        _mm_srav_epi32
    );
    variable!(__m128i, i64, 2, _mm_sllv_epi64, _mm_srlv_epi64);
    variable!(
        __m256i,
        i32,
        8,
        _mm256_sllv_epi32,
        _mm256_srlv_epi32,
        _mm256_srav_epi32
    );
    variable!(__m256i, i64, 4, _mm256_sllv_epi64, _mm256_srlv_epi64);

    let a: [u16; 16] = black_box(from_fn(|i| [32768, 65535, 0, 32767, 16384][i % 5]));
    let b: [u16; 16] = black_box(from_fn(|i| [32768, 65535, 1, 16384][i % 4]));
    // SAFETY: All arrays and vectors hold exactly 256 bits. The floating-point
    // permutation is compared as raw bits to cover NaNs and negative zero.
    unsafe {
        let x: __m256i = transmute(a);
        let y: __m256i = transmute(b);
        let avg: [u16; 16] = transmute(_mm256_avg_epu16(x, y));
        let prod: [i16; 16] = transmute(_mm256_mulhrs_epi16(x, y));
        for i in 0..16 {
            assert_eq!(avg[i], ((a[i] as u32 + b[i] as u32 + 1) >> 1) as u16);
            let p = (a[i] as i16 as i32) * (b[i] as i16 as i32);
            assert_eq!(prod[i], ((p + 0x4000) >> 15) as i16);
        }
        let a: [u8; 32] = transmute(x);
        let b: [u8; 32] = transmute(y);
        let sums: [u16; 16] = transmute(_mm256_mpsadbw_epu8::<0xe7>(x, y));
        assert_eq!(&sums[..8], &sad(&a, &b, 7));
        assert_eq!(&sums[8..], &sad(&a[16..], &b[16..], 4));
        let avg: [u8; 32] = transmute(_mm256_avg_epu8(x, y));
        for i in 0..32 {
            assert_eq!(avg[i], ((a[i] as u16 + b[i] as u16 + 1) >> 1) as u8);
        }
        let values = black_box([0u32, 1, 2, 3, 4, 5, 1 << 31, u32::MAX]);
        let indices = black_box([u32::MAX, 14, 9, 0, 4, 3, 2, 0x80000005]);
        let expected = indices.map(|i| values[(i & 7) as usize]);
        let idx: __m256i = transmute(indices);
        let ints: [u32; 8] = transmute(_mm256_permutevar8x32_epi32(
            transmute::<[u32; 8], __m256i>(values),
            idx,
        ));
        let floats: [u32; 8] = transmute(_mm256_permutevar8x32_ps(
            transmute::<[u32; 8], __m256>(values),
            idx,
        ));
        assert_eq!(ints, expected);
        assert_eq!(floats, expected);
    }
}

fn main() {
    // SAFETY: SSE2 is baseline on x86-64. Check additional features at runtime.
    unsafe {
        sse2();
        if is_x86_feature_detected!("ssse3") {
            ssse3();
        }
        if is_x86_feature_detected!("sse4.1") {
            sse41();
        }
        if is_x86_feature_detected!("avx") {
            avx();
        }
        if is_x86_feature_detected!("avx2") {
            avx2();
        }
    }
}
