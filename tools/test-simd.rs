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

// SSE4.1 and AVX packed rounding quiet signaling NaNs, preserve their
// payloads and report invalid even when precision exceptions are suppressed.
macro_rules! packed_round {
    ($ps:ty, $pd:ty, $n:literal, $ceil:ident, $floor:ident, $ceild:ident, $floord:ident) => {{
        // SAFETY: Each caller enables the named instructions. The arrays fill
        // one 128-bit or 256-bit vector, including every result lane.
        unsafe {
            let x: $ps = transmute(black_box([[0x7f80_0001u32, 0xff80_2345, 0xbf00_0000, 1]; $n]));
            let y: $pd = transmute(black_box([[0x7ff0_0000_0000_0042u64, 0xbfe0_0000_0000_0000]; $n]));
            for ((value, flags), half, tiny) in [
                (exception_flags(|| $ceil(x)), 0x8000_0000, 0x3f80_0000),
                (exception_flags(|| $floor(x)), 0xbf80_0000, 0),
            ] {
                let bits: [[u32; 4]; $n] = transmute(value);
                assert_eq!(bits, [[0x7fc0_0001, 0xffc0_2345, half, tiny]; $n]);
                assert_eq!(flags & 0x21, 1);
            }
            for ((value, flags), half) in [
                (exception_flags(|| $ceild(y)), 0x8000_0000_0000_0000),
                (exception_flags(|| $floord(y)), 0xbff0_0000_0000_0000),
            ] {
                let bits: [[u64; 2]; $n] = transmute(value);
                assert_eq!(bits, [[0x7ff8_0000_0000_0042, half]; $n]);
                assert_eq!(flags & 0x21, 1);
            }
        }
    }};
}

#[target_feature(enable = "sse4.1")]
fn sse41() {
    packed_round!(__m128, __m128d, 1, _mm_ceil_ps, _mm_floor_ps, _mm_ceil_pd, _mm_floor_pd);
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
    packed_round!(__m256, __m256d, 2, _mm256_ceil_ps, _mm256_floor_ps, _mm256_ceil_pd, _mm256_floor_pd);
    let quiet = _mm256_set1_pd(black_box(f64::NAN));
    let one = _mm256_set1_pd(1.0);
    assert_eq!(
        exception_flags(|| _mm256_cmp_pd::<_CMP_EQ_OS>(quiet, one)).1,
        1
    );
    assert_eq!(
        exception_flags(|| _mm256_cmp_pd::<_CMP_EQ_OQ>(quiet, one)).1,
        0
    );
    assert_eq!(exception_flags(|| _mm256_min_pd(quiet, one)).1, 1);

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

// COMI and UCOMI return an integer for lane zero. A different value in
// every upper lane catches accidental reductions or reads from those lanes.
macro_rules! comi {
    ($vec:ty, $ty:ty, $n:expr, $($op:ident),+ $(,)?) => {{
        let operations: [unsafe fn($vec, $vec) -> i32; 12] = [$($op),+];
        let pairs: [($ty, $ty); 7] = [
            (-0., 0.), (-2., 3.), (3., -2.), (<$ty>::NAN, 1.), (1., <$ty>::NAN),
            (<$ty>::NAN, <$ty>::NAN), (<$ty>::INFINITY, <$ty>::INFINITY),
        ];
        for (a, b) in black_box(pairs) {
            let mut x = [12.0 as $ty; $n];
            let mut y = [-3.0 as $ty; $n];
            x[0] = a;
            y[0] = b;
            // SAFETY: SSE2 is baseline on x86-64. Array sizes match.
            let x: $vec = unsafe { transmute(x) };
            let y: $vec = unsafe { transmute(y) };
            let expected = [a == b, a < b, a <= b, a > b, a >= b, a != b];
            for (i, op) in operations.iter().enumerate() {
                assert_eq!(unsafe { op(x, y) }, i32::from(expected[i % 6]));
            }
        }
    }};
}

// Integer-only reference for converting f32 to IEEE binary16. This test
// starts with default MXCSR, so rounding mode 4 is nearest, ties to even.
fn half_bits(value: f32, mode: i32) -> u16 {
    let bits = value.to_bits();
    let sign = ((bits >> 16) as u16) & 0x8000;
    let exp = (bits >> 23) & 255;
    let fraction = bits & 0x7f_ffff;
    if exp == 255 {
        return sign
            | 0x7c00
            | if fraction == 0 {
                0
            } else {
                0x200 | (fraction >> 13) as u16
            };
    }
    let outward = (mode == 1 && sign != 0) || (mode == 2 && sign == 0);
    if exp > 142 {
        return sign
            | if outward || mode == 0 || mode == 4 {
                0x7c00
            } else {
                0x7bff
            };
    }
    // Subnormals are counted in units of 2^-24. Normals lose 13 bits.
    let (base, shift) = if exp < 113 {
        (0, 126 - exp.max(1))
    } else {
        ((exp - 113) << 10, 13)
    };
    let significand = u128::from(fraction | if exp == 0 { 0 } else { 1 << 23 });
    let step = 1u128 << shift;
    let retained = base as u16 + (significand / step) as u16;
    let rest = significand % step;
    let round = match mode {
        0 | 4 => rest * 2 > step || (rest * 2 == step && retained & 1 != 0),
        _ => outward && rest != 0,
    };
    sign | (retained + u16::from(round))
}

#[target_feature(enable = "f16c")]
fn f16c() {
    // The four-lane operation ignores the high half of the input. Both
    // widths preserve NaN payloads, set the quiet bit and widen subnormals.
    let halves: [u16; 8] = black_box([
        0x7c01, 0xfdff, 0x8000, 0x0001, 0x7c00, 0xfc00, 0xfe55, 0x3c00,
    ]);
    let expected: [u32; 8] = [
        0x7fc0_2000, 0xffff_e000, 0x8000_0000, 0x3380_0000,
        0x7f80_0000, 0xff80_0000, 0xffca_a000, 0x3f80_0000,
    ];
    // SAFETY: F16C is enabled and the arrays match the vector widths.
    unsafe {
        let input: __m128i = transmute(halves);
        let four: [u32; 4] = transmute(_mm_cvtph_ps(input));
        let eight: [u32; 8] = transmute(_mm256_cvtph_ps(input));
        assert_eq!(four, expected[..4]);
        assert_eq!(eight, expected);
    }
    let narrow: [unsafe fn(__m128) -> __m128i; 5] = [
        _mm_cvtps_ph::<0>,
        _mm_cvtps_ph::<1>,
        _mm_cvtps_ph::<2>,
        _mm_cvtps_ph::<3>,
        _mm_cvtps_ph::<4>,
    ];
    let convert: [unsafe fn(__m256) -> __m128i; 5] = [
        _mm256_cvtps_ph::<0>,
        _mm256_cvtps_ph::<1>,
        _mm256_cvtps_ph::<2>,
        _mm256_cvtps_ph::<3>,
        _mm256_cvtps_ph::<4>,
    ];
    for values in black_box([
        [
            0.,
            -0.,
            1.,
            -1.,
            (1.0 + 1.0 / 2048.0),
            -(1.0 + 1.0 / 2048.0),
            (1.0 + 3.0 / 2048.0),
            -(1.0 + 3.0 / 2048.0),
        ],
        [
            65504.,
            -65504.,
            65520.,
            -65520.,
            f32::MAX,
            f32::MIN,
            f32::INFINITY,
            f32::NEG_INFINITY,
        ],
        [
            f32::from_bits(1),
            f32::from_bits(0x8000_0001),
            2f32.powi(-25),
            -2f32.powi(-25),
            2f32.powi(-24),
            2f32.powi(-14),
            f32::from_bits(0x7fc1_2345),
            f32::from_bits(0xff81_1234),
        ],
    ]) {
        // SAFETY: Runtime feature detection and matching vector widths.
        let input: __m256 = unsafe { transmute(values) };
        for (mode, op) in convert.iter().enumerate() {
            let got: [u16; 8] = unsafe { transmute(op(input)) };
            let four: [u16; 8] = unsafe { transmute(narrow[mode](_mm256_castps256_ps128(input))) };
            assert_eq!(&four[..4], &got[..4]);
            assert_eq!(&four[4..], &[0; 4]);
            assert_eq!(
                got,
                values.map(|v| half_bits(v, mode as i32)),
                "mode {mode}"
            );
        }
    }
}

#[inline(never)]
fn exception_flags<T>(operation: impl FnOnce() -> T) -> (T, u32) {
    use std::arch::asm;
    let mut before = 0u32;
    let mut after = 0u32;
    // SAFETY: Clear only sticky exception flags, leaving all controls intact.
    unsafe {
        asm!("stmxcsr [{}]", in(reg) &mut before);
        asm!("ldmxcsr [{}]", in(reg) &(before & !0x3f));
    }
    let result = black_box(operation());
    // SAFETY: Restore the original MXCSR before checking results.
    unsafe {
        asm!("stmxcsr [{}]", in(reg) &mut after);
        asm!("ldmxcsr [{}]", in(reg) &before);
    }
    (result, after & 0x3f)
}

#[target_feature(enable = "sse2")]
fn sse2() {
    let quiet = _mm_set1_ps(black_box(f32::NAN));
    let signaling = _mm_set1_ps(black_box(f32::from_bits(0x7f80_0001)));
    let one = _mm_set1_ps(1.0);
    assert_eq!(exception_flags(|| _mm_comieq_ss(quiet, one)), (0, 1));
    assert_eq!(exception_flags(|| _mm_ucomieq_ss(quiet, one)), (0, 0));
    assert_eq!(exception_flags(|| _mm_ucomieq_ss(signaling, one)), (0, 1));
    assert_eq!(exception_flags(|| _mm_cmple_ps(quiet, one)).1, 1);
    assert_eq!(exception_flags(|| _mm_cmpeq_ps(quiet, one)).1, 0);
    assert_eq!(exception_flags(|| _mm_max_ps(quiet, one)).1, 1);

    comi!(
        __m128,
        f32,
        4,
        _mm_comieq_ss,
        _mm_comilt_ss,
        _mm_comile_ss,
        _mm_comigt_ss,
        _mm_comige_ss,
        _mm_comineq_ss,
        _mm_ucomieq_ss,
        _mm_ucomilt_ss,
        _mm_ucomile_ss,
        _mm_ucomigt_ss,
        _mm_ucomige_ss,
        _mm_ucomineq_ss
    );
    comi!(
        __m128d,
        f64,
        2,
        _mm_comieq_sd,
        _mm_comilt_sd,
        _mm_comile_sd,
        _mm_comigt_sd,
        _mm_comige_sd,
        _mm_comineq_sd,
        _mm_ucomieq_sd,
        _mm_ucomilt_sd,
        _mm_ucomile_sd,
        _mm_ucomigt_sd,
        _mm_ucomige_sd,
        _mm_ucomineq_sd
    );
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

#[derive(Debug, PartialEq, Eq)]
struct PackedResult {
    mask: u128,
    index: i32,
    flags: [i32; 5],
}

// PCMPxSTRx compares byte or word strings. Explicit lengths use saturated
// absolute values and treat embedded zeroes as data. Implicit lengths stop
// at the first zero element.
fn packed_ref(mode: i32, a: [u8; 16], b: [u8; 16], lengths: Option<(i32, i32)>) -> PackedResult {
    let words = mode & 1 != 0;
    let width = if words { 8 } else { 16 };
    let decode = |data: [u8; 16]| -> [i32; 16] {
        from_fn(|i| match mode & 3 {
            0 => i32::from(data[i]),
            2 => i32::from(data[i] as i8),
            _ if i >= width => 0,
            1 => i32::from(u16::from_le_bytes([data[2 * i], data[2 * i + 1]])),
            _ => i32::from(i16::from_le_bytes([data[2 * i], data[2 * i + 1]])),
        })
    };
    let (a, b) = (decode(a), decode(b));
    let len = |v: &[i32]| v[..width].iter().position(|&x| x == 0).unwrap_or(width);
    let limit = |n: i32| (n.unsigned_abs() as usize).min(width);
    let (la, lb) = match lengths {
        Some((x, y)) => (limit(x), limit(y)),
        None => (len(&a), len(&b)),
    };
    let mut bits = 0u32;
    for j in 0..width {
        let matched = match mode & 12 {
            0 => j < lb && a[..la].contains(&b[j]),
            4 => {
                j < lb
                    && a[..la]
                        .as_chunks::<2>()
                        .0
                        .iter()
                        .any(|r| r[0] <= b[j] && b[j] <= r[1])
            }
            8 => a[..la].get(j) == b[..lb].get(j),
            // A prefix of a match may extend past the physical register.
            _ => (0..la.min(width - j)).all(|i| j + i < lb && a[i] == b[j + i]),
        };
        let invert = mode & 48 == 16 || (mode & 48 == 48 && j < lb);
        bits |= u32::from(matched ^ invert) << j;
    }
    let high = mode & 64 != 0;
    let index = if bits == 0 {
        width as i32
    } else if high {
        31 - bits.leading_zeros() as i32
    } else {
        bits.trailing_zeros() as i32
    };
    let mask = if high {
        let size = 128 / width;
        (0..width)
            .filter(|&i| bits & (1 << i) != 0)
            .fold(0u128, |m, i| m | (((1u128 << size) - 1) << (size * i)))
    } else {
        u128::from(bits)
    };
    let flags = [
        bits == 0 && lb == width,
        bits != 0,
        bits & 1 != 0,
        la < width,
        lb < width,
    ]
    .map(i32::from);
    PackedResult { mask, index, flags }
}

#[target_feature(enable = "sse4.2")]
fn packed<const M: i32>() {
    for (a, b) in black_box([
        (*b"ab\0xyz\0abcdefghj", *b"abab\0abc\0abcdefg"),
        (*b"abcdefghabcdefgh", *b"zzzzzzzzzzzzzzab"),
        ([0; 16], [1; 16]),
        ([1; 16], [0; 16]),
        (
            [253, 255, 3, 0, 7, 17, 0, 0, 255, 123, 0, 4, 6, 10, 12, 1],
            [254, 255, 2, 0, 8, 1, 0, 0, 12, 255, 0, 0, 1, 2, 3, 4],
        ),
    ]) {
        // SAFETY: SSE4.2 has been detected and all vectors are 128 bits.
        let x: __m128i = unsafe { transmute(a) };
        let y: __m128i = unsafe { transmute(b) };
        let got = PackedResult {
            mask: unsafe { transmute::<__m128i, u128>(_mm_cmpistrm::<M>(x, y)) },
            index: _mm_cmpistri::<M>(x, y),
            flags: [
                _mm_cmpistra::<M>(x, y),
                _mm_cmpistrc::<M>(x, y),
                _mm_cmpistro::<M>(x, y),
                _mm_cmpistrs::<M>(x, y),
                _mm_cmpistrz::<M>(x, y),
            ],
        };
        assert_eq!(
            got,
            packed_ref(M, a, b, None),
            "implicit {M:#x}, a={a:?}, b={b:?}"
        );
        for (la, lb) in [
            (0, 0),
            (1, 16),
            (2, 5),
            (3, 0),
            (-5, 7),
            (7, -8),
            (8, 8),
            (16, 16),
            (32, -42),
            (i32::MIN, i32::MAX),
        ] {
            let got = PackedResult {
                mask: unsafe { transmute::<__m128i, u128>(_mm_cmpestrm::<M>(x, la, y, lb)) },
                index: _mm_cmpestri::<M>(x, la, y, lb),
                flags: [
                    _mm_cmpestra::<M>(x, la, y, lb),
                    _mm_cmpestrc::<M>(x, la, y, lb),
                    _mm_cmpestro::<M>(x, la, y, lb),
                    _mm_cmpestrs::<M>(x, la, y, lb),
                    _mm_cmpestrz::<M>(x, la, y, lb),
                ],
            };
            assert_eq!(
                got,
                packed_ref(M, a, b, Some((la, lb))),
                "explicit {M:#x}, lengths {la}/{lb}, a={a:?}, b={b:?}"
            );
        }
    }
}

fn approx<const N: usize>(got: [f32; N], expected: [f32; N]) {
    for (x, y) in got.into_iter().zip(expected) {
        assert!((x - y).abs() <= y.abs() * (1.5 / 4096.0));
    }
}

#[target_feature(enable = "sse2")]
fn conversions() {
    // SAFETY: All vectors and their corresponding arrays are 128 bits.
    unsafe {
        let a = black_box([4.0_f32, 9.0, 16.0, 25.0]);
        let x: __m128 = transmute(a);
        approx(
            transmute::<__m128, [f32; 4]>(_mm_rcp_ps(x)),
            a.map(f32::recip),
        );
        approx(
            transmute::<__m128, [f32; 4]>(_mm_rsqrt_ps(x)),
            a.map(|v| v.sqrt().recip()),
        );
        let rcp: [f32; 4] = transmute(_mm_rcp_ss(x));
        let rsqrt: [f32; 4] = transmute(_mm_rsqrt_ss(x));
        assert_eq!(rcp[1..], a[1..]);
        assert_eq!(rsqrt[1..], a[1..]);
        approx([rcp[0], rsqrt[0]], [0.25, 0.5]);
        let y = _mm_set1_ps(black_box(-2.75));
        assert_eq!((_mm_cvtss_si32(y), _mm_cvttss_si32(y)), (-3, -2));
        assert_eq!((_mm_cvtss_si64(y), _mm_cvttss_si64(y)), (-3, -2));
        let d: __m128d = transmute(black_box([3.75_f64, f64::NAN]));
        assert_eq!((_mm_cvtsd_si32(d), _mm_cvttsd_si32(d)), (4, 3));
        assert_eq!((_mm_cvtsd_si64(d), _mm_cvttsd_si64(d)), (4, 3));
        let rounded: [i32; 4] = transmute(_mm_cvtpd_epi32(d));
        let trunc: [i32; 4] = transmute(_mm_cvttpd_epi32(d));
        assert_eq!(rounded, [4, i32::MIN, 0, 0]);
        assert_eq!(trunc, [3, i32::MIN, 0, 0]);
        let merged: [f32; 4] = transmute(_mm_cvtsd_ss(x, d));
        assert_eq!(merged, [3.75, 9.0, 16.0, 25.0]);
        let huge = _mm_set1_pd(black_box(5e12));
        assert_eq!(_mm_cvtsd_si32(huge), i32::MIN);
        assert_eq!(_mm_cvtsd_si64(huge), 5_000_000_000_000);
    }
}

#[target_feature(enable = "sse4.1")]
fn round_dot() {
    // SAFETY: All vectors and their corresponding arrays are 128 bits.
    unsafe {
        let a: __m128 = transmute(black_box([1.5_f32, 2.5, -0.25, -3.75]));
        let b: __m128 = transmute(black_box([1.0_f32, 2.0, 3.0, 4.0]));
        let rounded: [f32; 4] = transmute(_mm_round_ps::<0>(a));
        assert_eq!(
            rounded.map(f32::to_bits),
            [2.0, 2.0, -0.0, -4.0].map(f32::to_bits)
        );
        let low: [f32; 4] = transmute(_mm_round_ss::<1>(b, a));
        assert_eq!(low, [1.0, 2.0, 3.0, 4.0]);
        let inserted: [f32; 4] = transmute(_mm_insert_ps::<0xd4>(a, b));
        assert_eq!(inserted, [1.5, 4.0, 0.0, -3.75]);
        let dot: [f32; 4] = transmute(_mm_dp_ps::<0x95>(a, b));
        assert_eq!(dot, [-13.5, 0.0, -13.5, 0.0]);
        let d: __m128d = transmute(black_box([3.25_f64, -1.75]));
        let up: [f64; 2] = transmute(_mm_round_pd::<2>(d));
        assert_eq!(up, [4.0, -1.0]);
        let low: [f64; 2] = transmute(_mm_round_sd::<3>(_mm_set1_pd(9.0), d));
        assert_eq!(low, [3.0, 9.0]);
        let dot: [f64; 2] = transmute(_mm_dp_pd::<0x32>(d, d));
        assert_eq!(dot, [0.0, 13.625]);
    }
}

#[target_feature(enable = "avx")]
fn wide_float() {
    // SAFETY: Double-to-integer conversions narrow to 128 bits. All other
    // vectors and their corresponding arrays are 256 bits.
    unsafe {
        let a = black_box([1.5_f32, 2.5, 3.0, 4.0, 5.0, 6.0, 7.75, 8.0]);
        let x: __m256 = transmute(a);
        approx(
            transmute::<__m256, [f32; 8]>(_mm256_rcp_ps(x)),
            a.map(f32::recip),
        );
        approx(
            transmute::<__m256, [f32; 8]>(_mm256_rsqrt_ps(x)),
            a.map(|v| v.sqrt().recip()),
        );
        let rounded: [f32; 8] = transmute(_mm256_round_ps::<0>(x));
        assert_eq!(rounded, a.map(f32::round_ties_even));
        let dot: [f32; 8] = transmute(_mm256_dp_ps::<0xf1>(x, _mm256_set1_ps(1.0)));
        assert_eq!(dot, [11.0, 0.0, 0.0, 0.0, 26.75, 0.0, 0.0, 0.0]);
        let r: [i32; 8] = transmute(_mm256_cvtps_epi32(x));
        let t: [i32; 8] = transmute(_mm256_cvttps_epi32(x));
        assert_eq!(r, rounded.map(|v| v as i32));
        assert_eq!(t, a.map(|v| v as i32));
        let d: __m256d = transmute(black_box([1.5_f64, -3.75, 2.5, f64::INFINITY]));
        let down: [f64; 4] = transmute(_mm256_round_pd::<1>(d));
        assert_eq!(down, [1.0, -4.0, 2.0, f64::INFINITY]);
        let r: [i32; 4] = transmute(_mm256_cvtpd_epi32(d));
        let t: [i32; 4] = transmute(_mm256_cvttpd_epi32(d));
        assert_eq!(r, [2, -4, 2, i32::MIN]);
        assert_eq!(t, [1, -3, 2, i32::MIN]);
    }
}

#[target_feature(enable = "bmi1")]
fn bit_extract() {
    let x = black_box(0xfedc_ba98_7654_3210_u64);
    assert_eq!(_bextr_u64(x, 60, 9), 15);
    assert_eq!(_bextr_u64(x, 64, 1), 0);
    assert_eq!(_bextr_u32(x as u32, 8, 16), 0x5432);
    assert_eq!(_bextr_u32(x as u32, 2, 0), 0);
}

#[target_feature(enable = "bmi2")]
fn bit_masks() {
    let x = black_box(u64::MAX);
    assert_eq!(_bzhi_u64(x, 63), x >> 1);
    assert_eq!(_bzhi_u64(x, 64), x);
    assert_eq!(_bzhi_u32(x as u32, 2), 3);
    assert_eq!(_bzhi_u32(x as u32, 32), u32::MAX);
    let mask = black_box(0x8000_0001_0000_1100_u64);
    assert_eq!(_pdep_u64(9, mask), 0x8000_0000_0000_0100);
    assert_eq!(_pext_u64(0x8000_0001_0000_0000, mask), 12);
    assert_eq!(_pdep_u32(2, mask as u32), 0x1000);
    assert_eq!(_pext_u32(0x100, mask as u32), 1);
}

#[allow(deprecated)]
#[target_feature(enable = "sse2")]
fn memory_ops() {
    let mut bytes = [0xabu8; 18];
    let data: [u8; 16] = black_box(from_fn(|i| i as u8));
    let mask: [u8; 16] = black_box(from_fn(|i| [0, 1, 127, 128, 255][i % 5]));
    // SAFETY: The destination covers 16 bytes and both arrays are 128 bits.
    // Reload only the existing MXCSR and guard optional instructions via CPUID.
    unsafe {
        _mm_maskmoveu_si128(
            transmute::<[u8; 16], __m128i>(data),
            transmute::<[u8; 16], __m128i>(mask),
            bytes.as_mut_ptr().add(1).cast(),
        );
        _mm_sfence();
        if __cpuid(1).edx & (1 << 19) != 0 {
            _mm_clflush(bytes.as_ptr());
        }
        _mm_mfence();
        _mm_lfence();
        let csr = _mm_getcsr();
        _mm_setcsr(csr);
        assert_eq!(_mm_getcsr(), csr);
        if __cpuid(0x8000_0000).eax >= 0x8000_0001 && __cpuid(0x8000_0001).edx & (1 << 27) != 0 {
            let mut aux = 0;
            assert_ne!(__rdtscp(&mut aux), 0);
            black_box(aux);
        }
    }
    assert_eq!(bytes[0], 0xab);
    assert_eq!(bytes[17], 0xab);
    for i in 0..16 {
        assert_eq!(bytes[i + 1], if mask[i] >= 128 { data[i] } else { 0xab });
    }
}

#[target_feature(enable = "avx512f,avx512bw,avx512cd,avx512vl")]
fn packed512() {
    // SAFETY: Every array has the same size as the respective vector.
    unsafe {
        let data: [u16; 32] = black_box(from_fn(|i| 1000 + i as u16));
        let idx: [u16; 32] = black_box(from_fn(|i| 97 - 3 * i as u16));
        let x: __m512i = transmute(data);
        let y: __m512i = transmute(idx);
        let p: [u16; 32] = transmute(_mm512_permutexvar_epi16(y, x));
        assert_eq!(p, idx.map(|n| data[n as usize % 32]));
        let q: [u16; 32] = transmute(_mm512_permutex2var_epi16(x, y, _mm512_set1_epi16(-1)));
        assert_eq!(
            q,
            idx.map(|n| if n & 32 == 0 {
                data[n as usize % 32]
            } else {
                u16::MAX
            })
        );
        let shared: [u16; 32] = transmute(_mm512_sll_epi16(x, _mm_set_epi64x(-1, 3)));
        assert_eq!(shared, data.map(|n| n << 3));
        let shifted: [u16; 32] = transmute(_mm512_sllv_epi16(x, y));
        assert_eq!(
            shifted,
            from_fn(|i| data[i].checked_shl(idx[i] as u32).unwrap_or(0))
        );
        let avg: [u16; 32] = transmute(_mm512_avg_epu16(x, y));
        assert_eq!(avg, from_fn(|i| (data[i] + idx[i]).div_ceil(2)));
        let sum: [i32; 16] = transmute(_mm512_madd_epi16(x, y));
        let prod = |i: usize| i32::from(data[i]) * i32::from(idx[i]);
        assert_eq!(sum, from_fn(|i| prod(i * 2) + prod(i * 2 + 1)));
        let packed: [u8; 64] = transmute(_mm512_packus_epi16(x, y));
        assert_eq!(
            packed,
            from_fn(|i| if i % 16 < 8 {
                255
            } else {
                idx[i / 16 * 8 + i % 8] as u8
            })
        );
        let sad: [u64; 8] = transmute(_mm512_sad_epu8(_mm512_set1_epi8(-1), _mm512_set1_epi8(3)));
        assert_eq!(sad, [8 * 252; 8]);
        let db: [u16; 32] = transmute(_mm512_dbsad_epu8::<0x81>(
            _mm512_set1_epi8(7),
            _mm512_set1_epi8(3),
        ));
        assert_eq!(db, [16; 32]);
        let bytes: [u8; 64] = transmute(_mm512_shuffle_epi8(x, _mm512_set1_epi8(0)));
        assert_eq!(bytes, from_fn(|i| data[i / 16 * 8] as u8));
        let v: [i32; 16] = black_box(from_fn(|i| (i % 5) as i32));
        let lanes: __m512i = transmute(v);
        let old = _mm512_set1_epi32(-1);
        let mask = black_box(0x8005_u16);
        // Only the three active lanes may be accessed. Check the bytes
        // before and after each unaligned destination as well.
        let mut buffer = [-2i32; 5];
        _mm512_mask_compressstoreu_epi32(buffer.as_mut_ptr().add(1), mask, lanes);
        assert_eq!(buffer, [-2, v[0], v[2], v[15], -2]);
        let loaded: [i32; 16] = transmute(_mm512_mask_expandloadu_epi32(
            old,
            mask,
            buffer.as_ptr().add(1),
        ));
        assert_eq!(
            loaded,
            from_fn(|i| if mask & (1 << i) == 0 { -1 } else { v[i] })
        );
        let mut narrow = [7i8; 18];
        _mm512_mask_cvtsepi32_storeu_epi8(
            narrow.as_mut_ptr().add(1),
            mask,
            _mm512_set1_epi32(-300),
        );
        assert_eq!(
            narrow,
            from_fn(|i| if matches!(i, 1 | 3 | 16) { -128 } else { 7 })
        );
        // Enabled indices are distinct and in bounds relative to the
        // center pointer. The signed index is scaled in bytes.
        let mut dst = [-1_i32; 18];
        let offsets: [i32; 16] = black_box(from_fn(|i| 7 - i as i32));
        let indices: __m512i = transmute(offsets);
        let base = dst.as_mut_ptr().add(9);
        _mm512_mask_i32scatter_epi32::<4>(base, mask, indices, lanes);
        let gathered: [i32; 16] = transmute(_mm512_mask_i32gather_epi32::<4>(
            _mm512_set1_epi32(-2),
            mask,
            indices,
            base,
        ));
        for i in 0..16 {
            let active = mask & (1 << i) != 0;
            assert_eq!(dst[16 - i], if active { v[i] } else { -1 });
            assert_eq!(gathered[i], if active { v[i] } else { -2 });
        }
        assert_eq!((dst[0], dst[17]), (-1, -1));
        let compact: [i32; 16] = transmute(_mm512_mask_compress_epi32(old, mask, lanes));
        assert_eq!(compact[..3], [v[0], v[2], v[15]]);
        assert_eq!(compact[3..], [-1; 13]);
        let expanded: [i32; 16] = transmute(_mm512_mask_expand_epi32(old, mask, lanes));
        assert_eq!(
            expanded,
            from_fn(|i| match i {
                0 => v[0],
                2 => v[1],
                15 => v[2],
                _ => -1,
            })
        );
        let a = _mm512_set1_ps(black_box(4.0));
        let b = _mm512_set1_ps(black_box(5.0));
        let recip: [f32; 16] = transmute(_mm512_mask_rcp14_ps(b, mask, a));
        let root: [f32; 16] = transmute(_mm512_mask_rsqrt14_ps(b, mask, a));
        for i in 0..16 {
            if mask & (1 << i) != 0 {
                assert!((recip[i] - 0.25).abs() <= 0.25 / 16384.0);
                assert!((root[i] - 0.5).abs() <= 0.5 / 16384.0);
            } else {
                assert_eq!((recip[i], root[i]), (5.0, 5.0));
            }
        }
        let bits: [i32; 16] = transmute(_mm512_ternarylogic_epi32::<0x96>(
            lanes,
            _mm512_set1_epi32(5),
            _mm512_set1_epi32(10),
        ));
        assert_eq!(bits, v.map(|n| n ^ 5 ^ 10));
        let conflicts: [u32; 16] = transmute(_mm512_conflict_epi32(lanes));
        assert_eq!(
            conflicts,
            from_fn(|i| (0..i)
                .filter(|&j| v[j] == v[i])
                .fold(0, |m, j| m | (1 << j)))
        );
        let q: [i64; 4] = transmute(_mm256_srav_epi64(
            _mm256_set1_epi64x(-100),
            _mm256_set_epi64x(2, 0, 63, 65),
        ));
        assert_eq!(q, [-1, -1, -100, -25]);
    }
}

#[target_feature(enable = "avx512f")]
fn half_sae<const MODE: i32>(expected: u16) {
    // Halfway between 1.0 and the next representable half-precision value.
    let a = _mm512_set1_ps(black_box(1.0 + 1.0 / 2048.0));
    let (result, flags) = exception_flags(|| _mm512_maskz_cvt_roundps_ph::<MODE>(0x5555, a));
    // SAFETY: Both vector views are 256 bits.
    let lanes: [u16; 16] = unsafe { transmute(result) };
    assert_eq!(lanes, from_fn(|i| if i % 2 == 0 { expected } else { 0 }));
    assert_eq!(flags, 0, "exception flags for rounding mode {MODE}");
}

#[target_feature(enable = "avx512f,avx512dq")]
fn rounding512() {
    // SAFETY: The destination arrays have the same size as each result.
    unsafe {
        let a = _mm512_set1_ps(black_box(1.0));
        let half_ulp = _mm512_set1_ps(black_box(f32::EPSILON / 2.0));
        let near: [f32; 16] = transmute(_mm512_add_round_ps::<8>(a, half_ulp));
        let down: [f32; 16] = transmute(_mm512_add_round_ps::<9>(a, half_ulp));
        let up: [f32; 16] = transmute(_mm512_add_round_ps::<10>(a, half_ulp));
        let trunc: [f32; 16] = transmute(_mm512_add_round_ps::<11>(a, half_ulp));
        assert_eq!(near, [1.0; 16]);
        assert_eq!(down, near);
        assert_eq!(up, [1.0 + f32::EPSILON; 16]);
        assert_eq!(trunc, near);
        let alternate: [f32; 16] =
            transmute(_mm512_fmaddsub_round_ps::<8>(a, _mm512_set1_ps(3.0), a));
        assert_eq!(alternate, from_fn(|i| if i % 2 == 0 { 2.0 } else { 4.0 }));
        let nan = _mm512_set1_pd(black_box(f64::NAN));
        let four = _mm512_set1_pd(black_box(4.0));
        let max: [f64; 8] = transmute(_mm512_max_round_pd::<8>(nan, four));
        assert_eq!(max, [4.0; 8]);
        let square: [f64; 8] = transmute(_mm512_sqrt_round_pd::<8>(four));
        assert_eq!(square, [2.0; 8]);
        let above = _mm512_set1_epi32(black_box((1 << 24) + 1));
        let r: [f32; 16] = transmute(_mm512_cvt_roundepi32_ps::<10>(above));
        assert_eq!(r, [16_777_218.0; 16]);
        let unsigned = _mm512_set1_epi64(black_box(-1));
        let t: [f32; 8] = transmute(_mm512_cvtepu64_ps(unsigned));
        assert_eq!(t, [u64::MAX as f32; 8]);
    }
}

#[target_feature(enable = "avx512ifma,avx512vnni")]
fn multiply512() {
    // SAFETY: All vectors and corresponding arrays are 512 bits.
    unsafe {
        let x = _mm512_set1_epi64(black_box((1 << 52) + 5));
        let y = _mm512_set1_epi64(black_box(7));
        let low: [u64; 8] = transmute(_mm512_madd52lo_epu64(y, x, y));
        assert_eq!(low, [42; 8]);
        let z = _mm512_set1_epi32(black_box(i32::MAX));
        let bytes = _mm512_set1_epi8(black_box(1));
        let sat: [i32; 16] = transmute(_mm512_dpbusds_epi32(z, bytes, bytes));
        let wrap: [i32; 16] = transmute(_mm512_dpbusd_epi32(z, bytes, bytes));
        assert_eq!(sat, [i32::MAX; 16]);
        assert_eq!(wrap, [i32::MIN + 3; 16]);
    }
}

#[target_feature(enable = "avx512bf16")]
fn bfloat() {
    // SAFETY: The packed result contains 32 BF16 lanes, while the
    // single-input conversion produces half that size.
    unsafe {
        let a = _mm512_set1_ps(black_box(2.0));
        let b = _mm512_set1_ps(black_box(3.0));
        let packed = _mm512_cvtne2ps_pbh(a, b);
        let bits: [u16; 32] = transmute(packed);
        assert_eq!(bits[..16], [0x4040; 16]);
        assert_eq!(bits[16..], [0x4000; 16]);
        let p: [u16; 16] = transmute(_mm512_cvtneps_pbh(a));
        assert_eq!(p, [0x4000; 16]);
        let dot: [f32; 16] = transmute(_mm512_dpbf16_ps(a, packed, packed));
        assert_eq!(dot[..8], [20.0; 8]);
        assert_eq!(dot[8..], [10.0; 8]);
    }
}

// No entropy or availability assumptions: hardware may report failure,
// including on each successive call. Only the output lane may be written.
macro_rules! check_step {
    ($op:ident, $ty:ty) => {{
        let mut slots = [<$ty>::MAX; 3];
        for _ in 0..8 {
            let ok = $op(&mut slots[1]);
            assert!(matches!(ok, 0 | 1));
            assert!(ok == 1 || slots[1] == 0);
            assert!(slots[0] == <$ty>::MAX && slots[2] == <$ty>::MAX);
            black_box(slots[1]);
        }
    }};
}

#[target_feature(enable = "avx512f,avx512dq")]
fn narrow512() {
    // SAFETY: Each destination array matches its result vector's size.
    unsafe {
        let vals: [i32; 16] = black_box(from_fn(|i| 70 * (i as i32 - 8)));
        let x: __m512i = transmute(vals);
        let narrow: [i8; 16] = transmute(_mm512_mask_cvtsepi32_epi8(_mm_set1_epi8(3), 0xaaaa, x));
        assert_eq!(
            narrow,
            from_fn(|i| if i % 2 == 0 {
                3
            } else {
                vals[i].clamp(-128, 127) as i8
            })
        );
        let a = _mm512_set1_ps(black_box(-1.25));
        let round: [i32; 16] = transmute(_mm512_mask_cvt_roundps_epi32::<9>(x, 0x5555, a));
        assert_eq!(round, from_fn(|i| if i % 2 == 0 { -2 } else { vals[i] }));
        let d = _mm512_set1_pd(black_box(3.75));
        let trunc: [i64; 8] = transmute(_mm512_mask_cvttpd_epi64(_mm512_set1_epi64(5), 0xaa, d));
        assert_eq!(trunc, from_fn(|i| if i % 2 == 0 { 5 } else { 3 }));
        let exp: [f64; 8] = transmute(_mm512_mask_getexp_pd(d, 0xaa, d));
        assert_eq!(exp, from_fn(|i| if i % 2 == 0 { 3.75 } else { 1.0 }));
    }
}

#[target_feature(enable = "avx512f,avx512dq")]
fn evex() {
    // SAFETY: All arrays match the size of the corresponding vector.
    unsafe {
        let a = _mm512_set1_ps(black_box(2.25));
        let b = _mm512_set1_ps(black_box(3.0));
        let mask = black_box(0x8215_u16);
        assert_eq!(_mm512_mask_cmp_ps_mask::<1>(mask, a, b), mask);
        let nan = _mm512_set1_ps(black_box(f32::NAN));
        assert_eq!(_mm512_fpclass_ps_mask::<1>(nan), u16::MAX);
        let reduced: [f32; 16] = transmute(_mm512_reduce_ps::<0>(a));
        assert_eq!(reduced, [0.25; 16]);
        let mant: [f32; 16] = transmute(_mm512_mask_getmant_ps::<0, 0>(b, mask, a));
        assert_eq!(
            mant,
            from_fn(|i| if mask & (1 << i) == 0 { 3.0 } else { 1.125 })
        );
        const SAE: i32 = _MM_FROUND_CUR_DIRECTION | _MM_FROUND_NO_EXC;
        let quiet: [f32; 16] = transmute(_mm512_mask_getmant_round_ps::<0, 0, SAE>(b, mask, a));
        assert_eq!(quiet, mant);
        assert_eq!(_mm512_mask_cmp_round_ps_mask::<1, SAE>(mask, a, b), mask);
        let x = _mm512_set1_pd(black_box(1.5));
        let y = _mm512_set1_pd(black_box(2.5));
        let range: [f64; 8] = transmute(_mm512_mask_range_pd::<1>(x, 0xaa, x, y));
        assert_eq!(range, from_fn(|i| if i % 2 == 0 { 1.5 } else { 2.5 }));
        let scale: [f64; 8] = transmute(_mm512_mask_scalef_pd(y, 0xaa, x, y));
        assert_eq!(scale, from_fn(|i| if i % 2 == 0 { 2.5 } else { 6.0 }));
        let scalar = _mm_set1_ps(black_box(-1.25));
        assert_eq!(_mm_cvt_roundss_i32::<9>(scalar), -2);
        assert_eq!(_mm_comi_round_ss::<1, 8>(scalar, _mm_setzero_ps()), 1);
        assert_eq!(_mm_comi_round_ss::<1, SAE>(scalar, _mm_setzero_ps()), 1);
        let src = _mm_set1_ps(black_box(3.0));
        let sum: [f32; 4] = transmute(_mm_mask_add_round_ss::<8>(
            src,
            black_box(0),
            scalar,
            scalar,
        ));
        assert_eq!(sum, [3.0, -1.25, -1.25, -1.25]);
    }
}

#[target_feature(enable = "avx512fp16")]
fn half_evex() {
    // SAFETY: The packed half-precision values and arrays are 512 bits.
    unsafe {
        let a: __m512h = transmute(black_box([0x3c00_u16; 32]));
        let b: __m512h = transmute(black_box([0x4000_u16; 32]));
        let sum: [u16; 32] = transmute(_mm512_add_round_ph::<8>(a, b));
        assert_eq!(sum, [0x4200; 32]);
        assert_eq!(_mm512_cmp_ph_mask::<1>(a, b), u32::MAX);
        let zeros: __m512h = transmute(black_box([0_u16; 32]));
        assert_eq!(_mm512_fpclass_ph_mask::<2>(zeros), u32::MAX);
        let two: [u16; 32] = transmute(_mm512_cvtph_epu16(b));
        assert_eq!(two, [2; 32]);
        let integer: [i16; 32] = black_box(from_fn(|i| if i % 2 == 0 { 1 } else { 2 }));
        let packed: __m512i = transmute(integer);
        let encoded: [u16; 32] = transmute(_mm512_cvt_roundepi16_ph::<8>(packed));
        assert_eq!(
            encoded,
            from_fn(|i| if i % 2 == 0 { 0x3c00 } else { 0x4000 })
        );
        let complex: [u16; 32] = transmute(_mm512_mul_pch(a, b));
        assert_eq!(complex, from_fn(|i| if i % 2 == 0 { 0 } else { 0x4400 }));
    }
}

#[target_feature(enable = "avx512bitalg")]
fn bitshuffle() {
    let x = _mm512_set1_epi64(black_box(1));
    let indices = _mm512_set1_epi16(black_box(0x0100));
    assert_eq!(
        _mm512_bitshuffle_epi64_mask(x, indices),
        0x5555_5555_5555_5555
    );
}

fn main() {
    // SAFETY: SSE2 is baseline on x86-64. Check additional features at runtime.
    unsafe {
        sse2();
        conversions();
        memory_ops();
        // CPUID can expose individual subfeatures independently in a VM.
        let foundation = is_x86_feature_detected!("avx512f");
        if foundation {
            half_sae::<8>(0x3c00);
            half_sae::<9>(0x3c00);
            half_sae::<10>(0x3c01);
            half_sae::<11>(0x3c00);
            half_sae::<12>(0x3c00);
        }
        let byte_word = foundation && is_x86_feature_detected!("avx512bw");
        if byte_word && is_x86_feature_detected!("avx512fp16") {
            half_evex();
        }
        if byte_word && is_x86_feature_detected!("avx512bitalg") {
            bitshuffle();
        }
        if is_x86_feature_detected!("rdrand") {
            check_step!(_rdrand16_step, u16);
            check_step!(_rdrand32_step, u32);
            check_step!(_rdrand64_step, u64);
        }
        if is_x86_feature_detected!("rdseed") {
            check_step!(_rdseed16_step, u16);
            check_step!(_rdseed32_step, u32);
            check_step!(_rdseed64_step, u64);
        }
        if byte_word && is_x86_feature_detected!("avx512bf16") {
            bfloat();
        }
        if foundation && is_x86_feature_detected!("avx512dq") {
            rounding512();
            narrow512();
            evex();
        }
        if foundation
            && is_x86_feature_detected!("avx512ifma")
            && is_x86_feature_detected!("avx512vnni")
        {
            multiply512();
        }
        if byte_word && is_x86_feature_detected!("avx512cd") && is_x86_feature_detected!("avx512vl")
        {
            packed512();
        }
        if is_x86_feature_detected!("bmi1") {
            bit_extract();
        }
        if is_x86_feature_detected!("bmi2") {
            bit_masks();
        }
        if is_x86_feature_detected!("sse4.2") {
            // Exercise every aggregation, both element widths, signed and
            // unsigned ranges, all polarities and both result formats.
            packed::<0x00>();
            packed::<0x41>();
            packed::<0x04>();
            packed::<0x46>();
            packed::<0x05>();
            packed::<0x37>();
            packed::<0x08>();
            packed::<0x59>();
            packed::<0x38>();
            packed::<0x0c>();
            packed::<0x6d>();
            packed::<0xff>();
        }
        // The F16C bit alone does not imply OS support for saving YMM state.
        if is_x86_feature_detected!("avx") && is_x86_feature_detected!("f16c") {
            f16c();
        }
        if is_x86_feature_detected!("ssse3") {
            ssse3();
        }
        if is_x86_feature_detected!("sse4.1") {
            sse41();
            round_dot();
        }
        if is_x86_feature_detected!("avx") {
            avx();
            wide_float();
            _mm256_zeroall();
        }
        if is_x86_feature_detected!("avx2") {
            avx2();
        }
    }
}
