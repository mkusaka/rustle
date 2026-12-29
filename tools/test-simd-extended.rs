//! Check SIMD outside native integer and floating-point lane widths.
#![feature(core_intrinsics, repr_simd, portable_simd, f16, f128)]
#![allow(internal_features)]
use std::hint::black_box;
use std::intrinsics::simd::*;
use std::mem::transmute;
use std::simd::{Simd, StdFloat, num::SimdFloat, simd_swizzle};

#[derive(Copy, Clone)]
#[repr(simd)]
struct Q([f128; 2]);

fn check_four_lanes() {
    // Halfway between adjacent binary16 values on opposite sides of an
    // odd significand. Both narrow to the even neighbor.
    let values = black_box([1.0 + 1.0 / 2048.0f32, -0.0, 1.0 + 3.0 / 2048.0, 65504.0]);
    let half = Simd::from_array(values).cast::<f16>();
    assert_eq!(half.to_bits().to_array(), [0x3c00, 0x8000, 0x3c02, 0x7bff]);
    let bits = black_box([0x7c01u16, 1, 0xfc00, 0xffff]);
    let other = Simd::from_array(bits.map(f16::from_bits));
    let mix = simd_swizzle!(half, other, [4, 3, 5, 0]);
    assert_eq!(mix.to_bits().to_array(), [0x7c01, 0x7bff, 1, 0x3c00]);
    let rev = simd_swizzle!(mix, [3, 2, 1, 0]);
    assert_eq!(rev.to_bits().to_array(), [0x3c00, 1, 0x7bff, 0x7c01]);
    let x = Simd::from_array(black_box([0.5f16, 1.5, -2.5, 3.5]));
    assert_eq!(x.round_ties_even().to_array(), [0., 2., -2., 4.]);
}

fn check_saturating_casts() {
    // Use literal expectations so a bug shared with scalar casts is visible.
    macro_rules! check {
        ($lane:ident) => {{
            let values = Simd::from_array(black_box([
                $lane::NAN,
                $lane::INFINITY,
                $lane::NEG_INFINITY,
                -2.75,
                -129.0,
                126.75,
                254.5,
                256.0,
            ]));
            assert_eq!(values.cast::<i8>().to_array(), [0, 127, -128, -2, -128, 126, 127, 127]);
            assert_eq!(values.cast::<u8>().to_array(), [0, 255, 0, 0, 0, 126, 254, 255]);
        }};
    }
    check!(f16);
    check!(f32);
    check!(f64);
}

fn check_simd_rounding() {
    macro_rules! check {
        ($lane:ident) => {{
            let input: [$lane; 8] = black_box([-0.5, 0.5, -1.5, 1.5, -2.5, 2.5, -3.5, 3.5]);
            let expected: [$lane; 8] = [-0.0, 0.0, -2.0, 2.0, -2.0, 2.0, -4.0, 4.0];
            let actual = Simd::from_array(input).round_ties_even().to_array();
            assert_eq!(actual.map($lane::to_bits), expected.map($lane::to_bits));
        }};
    }
    check!(f16);
    check!(f32);
    check!(f64);
}

fn check_sign() {
    for base in (0..65536).step_by(8) {
        let bits = black_box(std::array::from_fn::<_, 8, _>(|i| (base + i) as u16));
        let value = Simd::from_array(bits.map(f16::from_bits));
        assert_eq!(value.cast::<f16>().to_bits().to_array(), bits);
        assert_eq!(value.abs().to_bits().to_array(), bits.map(|x| x & 0x7fff));
    }
    let bits = black_box([0xffff0000000000000000000000000001u128, 1 << 127]);
    unsafe {
        let v = transmute::<[u128; 2], Q>(bits);
        assert_eq!(transmute::<Q, [u128; 2]>(simd_as::<Q, Q>(v)), bits);
        assert_eq!(transmute::<Q, [u128; 2]>(simd_cast::<Q, Q>(v)), bits);
        assert_eq!(
            transmute::<Q, [u128; 2]>(simd_fabs(v)),
            bits.map(|x| x & !(1 << 127))
        );
        assert_eq!(
            transmute::<Q, [u128; 2]>(simd_neg(v)),
            bits.map(|x| x ^ (1 << 127))
        );
    }
}

fn check_scalar_rounding() {
    let values = black_box([-0.5f128, 0.5, -1.5, 1.5, -2.5, 2.5, -3.5, 3.5]);
    let expected = [-0.0f128, 0.0, -2.0, 2.0, -2.0, 2.0, -4.0, 4.0];
    assert_eq!(values.map(|x| x.round_ties_even().to_bits()), expected.map(f128::to_bits));
}

fn check_arithmetic() {
    let a = black_box(Q([2., -3.]));
    let b = black_box(Q([4., 2.]));
    let c = black_box(Q([0.5, -2.5]));
    let ones = black_box(Q([1., 1.]));
    let zeros = black_box(Q([0., 0.]));
    let lanes = |v: Q| unsafe { transmute::<Q, [f128; 2]>(v) };
    unsafe {
        assert_eq!(lanes(simd_add(a, b)), [6., -1.]);
        assert_eq!(lanes(simd_sub(a, b)), [-2., -5.]);
        assert_eq!(lanes(simd_mul(a, b)), [8., -6.]);
        assert_eq!(lanes(simd_div(a, b)), [0.5, -1.5]);
        assert_eq!(lanes(simd_rem(a, b)), [2., -1.]);
        assert_eq!(lanes(simd_fma(a, b, c)), [8.5, -8.5]);
        assert_eq!(lanes(simd_relaxed_fma(a, b, c)), [8.5, -8.5]);
        assert_eq!(simd_reduce_add_ordered(a, 4.0f128), 3.);
        assert_eq!(simd_reduce_mul_ordered(a, 4.0f128), -24.);
        assert_eq!(simd_reduce_add_unordered::<_, f128>(a), -1.);
        assert_eq!(simd_reduce_mul_unordered::<_, f128>(a), -6.);
        assert_eq!(lanes(simd_round(c)), [1., -3.]);
        let even_bits = |v: Q| lanes(simd_round_ties_even(v)).map(f128::to_bits);
        assert_eq!(even_bits(c), [0., -2.].map(f128::to_bits));
        assert_eq!(
            even_bits(black_box(Q([-0.5, 2.5]))),
            [(-0.0f128).to_bits(), 2.0f128.to_bits()]
        );
        assert_eq!(
            even_bits(black_box(Q([-1.5, 3.5]))),
            [-2., 4.].map(f128::to_bits)
        );
        assert_eq!(lanes(simd_floor(c)), [0., -3.]);
        assert_eq!(lanes(simd_ceil(c)), [1., -2.]);
        assert_eq!(lanes(simd_trunc(c)), [0., -2.]);
        assert_eq!(lanes(simd_fsqrt(ones)), [1., 1.]);
        assert_eq!(lanes(simd_fsin(zeros)), [0., 0.]);
        assert_eq!(lanes(simd_fcos(zeros)), [1., 1.]);
        assert_eq!(lanes(simd_fexp(zeros)), [1., 1.]);
        assert_eq!(lanes(simd_fexp2(zeros)), [1., 1.]);
        assert_eq!(lanes(simd_flog(ones)), [0., 0.]);
        assert_eq!(lanes(simd_flog2(ones)), [0., 0.]);
        assert_eq!(lanes(simd_flog10(ones)), [0., 0.]);
    }
}

fn check_wide_integers() {
    #[derive(Copy, Clone)]
    #[repr(simd)]
    struct I([i128; 2]);
    #[derive(Copy, Clone)]
    #[repr(simd)]
    struct U([u128; 2]);

    let x = black_box([i128::MIN + 33, i128::MAX - 22]);
    let y = black_box([15i128, -(1 << 66)]);
    let signed = |v| unsafe { transmute::<I, [i128; 2]>(v) };
    let unsigned = |v| unsafe { transmute::<U, [u128; 2]>(v) };
    unsafe {
        let (a, b) = (I(x), I(y));
        assert_eq!(signed(simd_div(a, b)), [x[0] / y[0], x[1] / y[1]]);
        assert_eq!(signed(simd_rem(a, b)), [x[0] % y[0], x[1] % y[1]]);
        assert_eq!(simd_reduce_min::<_, i128>(a), x[0]);
        assert_eq!(simd_reduce_max::<_, i128>(a), x[1]);
        let x = black_box([u128::MAX - 123, 1 << 126]);
        let y = black_box([(1u128 << 70) + 3, 13]);
        let (a, b) = (U(x), U(y));
        assert_eq!(unsigned(simd_div(a, b)), [x[0] / y[0], x[1] / y[1]]);
        assert_eq!(unsigned(simd_rem(a, b)), [x[0] % y[0], x[1] % y[1]]);
    }
}

fn check_packed() {
    use std::simd::num::{SimdInt, SimdUint};

    macro_rules! check {
        ($ty:ty, $n:literal) => {{
            let x = black_box(std::array::from_fn::<_, $n, _>(|i| {
                if i % 2 == 0 { <$ty>::MAX } else { <$ty>::MIN }
            }));
            let y = black_box(std::array::from_fn(|i| (i + 1) as $ty));
            let a = Simd::from_array(x);
            let b = Simd::from_array(y);
            let add = (a + b).to_array();
            let sub = (a - b).to_array();
            let sat_add = a.saturating_add(b).to_array();
            let sat_sub = a.saturating_sub(b).to_array();
            for i in 0..$n {
                assert_eq!(add[i], x[i].wrapping_add(y[i]));
                assert_eq!(sub[i], x[i].wrapping_sub(y[i]));
                assert_eq!(sat_add[i], x[i].saturating_add(y[i]));
                assert_eq!(sat_sub[i], x[i].saturating_sub(y[i]));
            }
        }};
    }

    check!(u8, 64);
    check!(i8, 16);
    check!(u16, 16);
    check!(i16, 8);
    check!(u32, 4);
    check!(i64, 4);
    check!(i16, 7); // Padding must stay outside the vectorized path.
}

fn check_masked_indexing() {
    use std::simd::Mask;

    let source = black_box([10i32, 20, 30, 40, 50]);
    let indices = black_box([4, 0, 5, 2, 0, usize::MAX, 1, 4]);
    let values = black_box([-1, -2, -3, -4, -5, -6, -7, -8]);
    let idx = Simd::from_array(indices);
    let lanes = Simd::from_array(values);
    for bits in 0u64..256 {
        let mask = Mask::<isize, 8>::from_bitmask(black_box(bits));
        let mut gathered = values;
        let mut scattered = source;
        // The last enabled lane wins when several lanes target the same index.
        for (lane, &index) in indices.iter().enumerate() {
            if bits & (1 << lane) != 0 && index < source.len() {
                gathered[lane] = source[index];
                scattered[index] = values[lane];
            }
        }
        let result = Simd::gather_select(&source, mask, idx, lanes);
        assert_eq!(result.to_array(), gathered, "gather mask {bits:#x}");
        let mut output = source;
        lanes.scatter_select(&mut output, mask, idx);
        assert_eq!(output, scattered, "scatter mask {bits:#x}");
    }
}

fn main() {
    check_masked_indexing();
    check_packed();
    check_wide_integers();
    check_sign();
    check_four_lanes();
    check_saturating_casts();
    check_simd_rounding();
    check_scalar_rounding();
    check_arithmetic();
}
