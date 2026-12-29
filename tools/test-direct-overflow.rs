//! Exercise both fields of scalar checked-arithmetic intrinsic results.
#![feature(link_llvm_intrinsics)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;

macro_rules! check {
    ($int:ident, $uint:ident) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.sadd.with.overflow.", stringify!($int))]
            fn sadd(x: $int, y: $int) -> ($int, bool);
            #[link_name = concat!("llvm.ssub.with.overflow.", stringify!($int))]
            fn ssub(x: $int, y: $int) -> ($int, bool);
            #[link_name = concat!("llvm.smul.with.overflow.", stringify!($int))]
            fn smul(x: $int, y: $int) -> ($int, bool);
            #[link_name = concat!("llvm.uadd.with.overflow.", stringify!($int))]
            fn uadd(x: $uint, y: $uint) -> ($uint, bool);
            #[link_name = concat!("llvm.usub.with.overflow.", stringify!($int))]
            fn usub(x: $uint, y: $uint) -> ($uint, bool);
            #[link_name = concat!("llvm.umul.with.overflow.", stringify!($int))]
            fn umul(x: $uint, y: $uint) -> ($uint, bool);
        }

        let values = black_box([
            $int::MIN,
            $int::MIN + 1,
            -(1 << ($int::BITS / 2)),
            -2,
            -1,
            0,
            1,
            2,
            1 << ($int::BITS / 2),
            $int::MAX - 1,
            $int::MAX,
        ]);
        unsafe {
            for x in values {
                for y in values {
                    assert_eq!(sadd(x, y), x.overflowing_add(y));
                    assert_eq!(ssub(x, y), x.overflowing_sub(y));
                    assert_eq!(smul(x, y), x.overflowing_mul(y));
                    let (x, y) = (x as $uint, y as $uint);
                    assert_eq!(uadd(x, y), x.overflowing_add(y));
                    assert_eq!(usub(x, y), x.overflowing_sub(y));
                    assert_eq!(umul(x, y), x.overflowing_mul(y));
                }
            }
            // Force tuple storage and also check explicit wrapping values
            // independently of how the backend compiles overflowing_*.
            let pairs = black_box([
                sadd($int::MAX, 1),
                ssub($int::MIN, 1),
                smul($int::MIN, -1),
                smul($int::MIN, 1),
            ]);
            assert_eq!(pairs[0], ($int::MIN, true));
            assert_eq!(pairs[1], ($int::MAX, true));
            assert_eq!(pairs[2], ($int::MIN, true));
            assert_eq!(pairs[3], ($int::MIN, false));
            assert_eq!(uadd($uint::MAX, 1), (0, true));
            assert_eq!(usub(0, 1), ($uint::MAX, true));
            assert_eq!(umul($uint::MAX, 2), ($uint::MAX - 1, true));
            assert_eq!(umul($uint::MAX, 1), ($uint::MAX, false));
        }
    }};
}

fn main() {
    check!(i8, u8);
    check!(i16, u16);
    check!(i32, u32);
    check!(i64, u64);
    check!(i128, u128);
}
