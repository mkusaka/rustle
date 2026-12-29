//! Pin the in-place call destination independently of MIR optimization level.
#![feature(core_intrinsics, custom_mir, f16, portable_simd, repr_simd)]
#![allow(internal_features, unsafe_op_in_unsafe_fn)]

use core::intrinsics::mir::*;
use core::intrinsics::simd::simd_shuffle;
use std::hint::black_box;
use std::simd::{Simd, simd_swizzle};

#[repr(simd)]
struct Index([u32; 8]);

#[cfg(not(bad_index))]
const ORDER: Index = Index([7, 6, 5, 4, 11, 10, 9, 8]);
#[cfg(bad_index)]
const ORDER: Index = Index([7, 6, 5, 4, 11, 10, 9, u32::MAX]);

type Vector = Simd<f16, 8>;

#[inline(never)]
#[custom_mir(dialect = "runtime", phase = "optimized")]
unsafe fn reverse(mut x: Vector) -> Vector {
    mir! {
        {
            Call(x = simd_shuffle(x, x, ORDER), ReturnTo(done), UnwindUnreachable())
        }
        done = {
            RET = x;
            Return()
        }
    }
}

fn main() {
    use std::simd::num::SimdFloat;
    let bits = black_box([0x7c01u16, 1, 0xfc00, 0, 0x8000, 0xff01, 0x7c00, 0x3c00]);
    let v = Simd::from_array(bits.map(f16::from_bits));
    let mut expected = bits;
    expected.reverse();
    // SAFETY: Each selector indexes one of the two eight-lane inputs.
    let actual = unsafe { reverse(v) };
    assert_eq!(actual.to_bits().to_array(), expected);
    let other = simd_swizzle!(v, [7, 6, 5, 4, 3, 2, 1, 0]);
    assert_eq!(other.to_bits().to_array(), expected);
}
