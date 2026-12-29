//! Stable public API. No feature gates, including for const evaluation.
use std::hint::black_box;

macro_rules! check {
    ($ty:ty) => {{
        const WIDTH: u32 = <$ty>::BITS;
        const A: $ty = 0xa5 as $ty | ((0xc3 as $ty) << (WIDTH - 8));
        const B: $ty = 0x3c as $ty | ((0xda as $ty) << (WIDTH - 8));
        const LEFT: $ty = A.funnel_shl(B, 1);
        const RIGHT: $ty = A.funnel_shr(B, WIDTH - 1);
        assert_eq!(LEFT, (A << 1) | (B >> (WIDTH - 1)));
        assert_eq!(RIGHT, LEFT);
        let (a, b) = black_box((A, B));
        for n in black_box([0, 1, WIDTH / 2, WIDTH - 1]) {
            let left = (a << n) | b.unbounded_shr(WIDTH - n);
            let right = (b >> n) | a.unbounded_shl(WIDTH - n);
            assert_eq!(a.funnel_shl(b, n), left);
            assert_eq!(a.funnel_shr(b, n), right);
            // SAFETY: all four counts are strictly less than the type width.
            unsafe {
                assert_eq!(a.unchecked_funnel_shl(b, n), left);
                assert_eq!(a.unchecked_funnel_shr(b, n), right);
            }
        }
    }};
}

fn main() {
    check!(u8);
    check!(u16);
    check!(u32);
    check!(u64);
    check!(u128);
    check!(usize);
}
