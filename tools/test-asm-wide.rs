//! Verify all input and output words of wide inline-asm operands.
use std::arch::{asm, x86_64::*};

macro_rules! vector {
    ($name:ident, $class:ident, $ty:ty, $len:literal, $feature:literal) => {
        #[target_feature(enable = $feature)]
        unsafe fn $name() {
            let src: [u64; $len] = std::array::from_fn(|i| (i as u64 + 1) * 0x1000_0000_0000_0001);
            let mut val: $ty = unsafe { std::mem::transmute(src) };
            let dst: $ty;
            unsafe {
                asm!(
                    "vpaddq {sum}, {sum}, {rhs}",
                    "vpsubq {dst}, {rhs}, {sum}",
                    sum = inout($class) val,
                    rhs = in($class) std::mem::transmute::<[u64; $len], $ty>(src),
                    dst = lateout($class) dst,
                    options(nostack, nomem),
                );
            }
            let sum: [u64; $len] = unsafe { std::mem::transmute(val) };
            let out: [u64; $len] = unsafe { std::mem::transmute(dst) };
            assert_eq!(sum, src.map(|v| v.wrapping_mul(2)));
            assert_eq!(out, src.map(|v| v.wrapping_neg()));
        }
    };
}

vector!(ymm, ymm_reg, __m256i, 4, "avx2");
vector!(zmm, zmm_reg, __m512i, 8, "avx512f");

fn wrapped_xmm() {
    let src = [0x1234_u64, 0x7890_1234_5678_9000];
    let mut input =
        std::mem::MaybeUninit::new(unsafe { std::mem::transmute::<[u64; 2], __m128i>(src) });
    let output: std::mem::MaybeUninit<__m128i>;
    unsafe {
        asm!(
            "paddq {v}, {v}", "movdqa {dst}, {v}",
            v = inout(xmm_reg) input, dst = out(xmm_reg) output,
            options(nostack, nomem),
        );
        let expected = src.map(|x| x.wrapping_mul(2));
        assert_eq!(
            std::mem::transmute::<__m128i, [u64; 2]>(input.assume_init()),
            expected
        );
        assert_eq!(
            std::mem::transmute::<__m128i, [u64; 2]>(output.assume_init()),
            expected
        );
    }
}

fn main() {
    wrapped_xmm();
    if is_x86_feature_detected!("avx2") {
        unsafe { ymm() };
    }
    if is_x86_feature_detected!("avx512f") {
        unsafe { zmm() };
    }
}
