use core::hint::black_box;
use core::simd::{Simd, prelude::*, simd_swizzle};

use core::intrinsics::simd::*;

macro_rules! check_lanes {
    ($ty:ty, $name:ident, $code:expr) => {{
        #[repr(simd)]
        #[derive(Copy, Clone)]
        struct $name([$ty; 4]);

        fn lanes(x: $name) -> [$ty; 4] {
            unsafe { core::mem::transmute(x) }
        }

        let x = $name(black_box([1.5, -2.5, 0.5, -0.5]));
        let y = $name(black_box([2.0; 4]));
        let z = $name(black_box([1.0; 4]));
        unsafe {
            if lanes(simd_floor(x)) != [1.0, -3.0, 0.0, -1.0]
                || lanes(simd_ceil(x)) != [2.0, -2.0, 1.0, 0.0]
                || lanes(simd_trunc(x)) != [1.0, -2.0, 0.0, 0.0]
                || lanes(simd_round(x)) != [2.0, -3.0, 1.0, -1.0]
                || lanes(simd_round_ties_even(x)) != [2.0, -2.0, 0.0, 0.0]
                || lanes(simd_fabs(x)) != [1.5, 2.5, 0.5, 0.5]
                || lanes(simd_neg(x)) != [-1.5, 2.5, -0.5, 0.5]
                || lanes(simd_fsqrt(simd_mul(x, x))) != lanes(simd_fabs(x))
                || lanes(simd_add(x, y)) != [3.5, -0.5, 2.5, 1.5]
                || lanes(simd_sub(x, y)) != [-0.5, -4.5, -1.5, -2.5]
                || lanes(simd_div(x, y)) != [0.75, -1.25, 0.25, -0.25]
                || lanes(simd_rem(x, y)) != [1.5, -0.5, 0.5, -0.5]
                || lanes(simd_fma(x, y, z)) != [4.0, -4.0, 2.0, 0.0]
                || lanes(simd_relaxed_fma(x, y, z)) != [4.0, -4.0, 2.0, 0.0]
                || simd_reduce_mul_ordered::<_, $ty>(y, 2.0) != 32.0
                || simd_reduce_add_ordered::<_, $ty>(x, 5.0) != 4.0
            {
                return $code;
            }
        }
    }};
}

#[inline(never)]
fn mix(x: Simd<u32, 4>, y: Simd<u32, 4>) -> Simd<u32, 4> {
    let sum = x.saturating_add(y);
    simd_swizzle!(sum, [2, 0, 3, 1])
}

pub fn run() -> usize {
    let a = Simd::from_array(black_box([3, 9, u32::MAX, 77]));
    let b = Simd::from_array(black_box([6, 3, 2, 11]));
    let c = mix(a, b);
    if c.to_array() != [u32::MAX, 9, 88, 12] {
        return 1;
    }
    let f: Simd<f32, 4> = b.cast();
    let d = f * f + f;
    unsafe {
        if simd_reduce_add_unordered::<_, f32>(f) != 22.0
            || simd_reduce_mul_unordered::<_, f32>(f) != 396.0
        {
            return 9;
        }
    }
    if d.to_array() != [42.0, 12.0, 6.0, 132.0] || d.reduce_sum() != 192.0 {
        return 2;
    }
    let mask = f.simd_gt(Simd::splat(3.0));
    if mask.to_bitmask() != 9 || mask.select(a, b).to_array() != [3, 3, 2, 77] {
        return 3;
    }
    let data = black_box([9.0f64, 16.0, 2.25, -2.25]);
    let x = Simd::<f64, 2>::gather_or_default(&data, Simd::from_array([2, 3]));
    let y = x.abs() / Simd::splat(1.5);
    if y.to_array() != [1.5, 1.5] || (y + y).reduce_product() != 9.0 {
        return 4;
    }
    let p = Simd::<i8, 16>::splat(black_box(-120));
    let q = p.saturating_sub(Simd::splat(40));
    if q.to_array() != [-128; 16] {
        return 5;
    }
    check_lanes!(f16, Half, 6);
    check_lanes!(f32, Single, 7);
    check_lanes!(f64, Double, 8);
    0
}
