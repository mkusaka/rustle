//! Equal-size register pairs with different component widths on x86-64.
use std::hint::black_box;
use std::mem::{offset_of, size_of, transmute};

macro_rules! check {
    ($wide:ty, $small:ty, $a:expr, $b:expr) => {{
        const _: () = {
            assert!(size_of::<($wide, $wide)>() == 2 * size_of::<$wide>());
            assert!(offset_of!(($wide, $wide), 1) == size_of::<$wide>());
            assert!(offset_of!(($small, $wide), 1) == size_of::<$wide>());
            assert!(offset_of!(($wide, $small), 1) == size_of::<$wide>());
        };
        #[inline(never)]
        fn left(input: ($wide, $wide)) -> ($small, $wide) {
            // SAFETY: Both source words are fully initialized. Only the
            // destination has padding and all integer bit patterns are valid.
            unsafe { transmute::<($wide, $wide), ($small, $wide)>(input) }
        }
        #[inline(never)]
        fn right(input: ($wide, $wide)) -> ($wide, $small) {
            // SAFETY: As above, there is no source padding.
            unsafe { transmute::<($wide, $wide), ($wide, $small)>(input) }
        }
        let pair = ($a as $wide, $b as $wide);
        assert_eq!(left(pair), ($a as $small, pair.1));
        assert_eq!(right(pair), (pair.0, $b as $small));
    }};
}

#[inline(never)]
fn mixed(input: (f64, f64)) -> (u64, f32) {
    // SAFETY: Two adjacent f64 values fully initialize the destination.
    unsafe { transmute::<(f64, f64), (u64, f32)>(input) }
}

#[inline(never)]
fn same_width(input: (f32, u32)) -> (u32, f32) {
    // SAFETY: The fields have matching sizes and permit all bit patterns.
    unsafe { transmute::<(f32, u32), (u32, f32)>(input) }
}

fn main() {
    let (a, b) = black_box((
        0xfeed_face_dead_beef_0123_4567_89ab_cdef_u128,
        0x1234_5678_9abc_def0_fedc_ba98_7654_3210_u128,
    ));
    check!(u16, u8, a, b);
    check!(u32, u16, a, b);
    check!(u64, u32, a, b);
    check!(u128, u64, a, b);
    let input = black_box((-1.5, f64::from_bits(0x4000_0000_3f80_0000)));
    assert_eq!(mixed(input), ((-1.5_f64).to_bits(), 1.0));
    let input = black_box((-0.0, 1.25_f32.to_bits()));
    assert_eq!(same_width(input), ((-0.0_f32).to_bits(), 1.25));
}
