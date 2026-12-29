#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;

macro_rules! compare {
    ($arg:ident, $res:ident) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.scmp.", stringify!($res), ".", stringify!($arg))]
            fn signed(a: $arg, b: $arg) -> $res;
            #[link_name = concat!("llvm.ucmp.", stringify!($res), ".", stringify!($arg))]
            fn unsigned(a: $arg, b: $arg) -> $res;
        }
        let cases = black_box([$arg::MIN, -1, 0, 1, $arg::MAX]);
        for x in cases {
            for y in cases {
                let a = (x as i128) as u128;
                let b = (y as i128) as u128;
                assert_eq!(unsafe { signed(x, y) }, x.cmp(&y) as $res);
                assert_eq!(unsafe { unsigned(x, y) }, a.cmp(&b) as $res);
            }
        }
    }};
}

#[repr(simd)]
#[derive(Clone, Copy)]
struct Inputs([u32; 4]);

#[repr(simd)]
#[derive(Clone, Copy)]
struct Results([i16; 4]);

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.scmp.v4i16.v4i32"]
    fn signed_lanes(a: Inputs, b: Inputs) -> Results;
    #[link_name = "llvm.ucmp.v4i16.v4i32"]
    fn unsigned_lanes(a: Inputs, b: Inputs) -> Results;
}

fn main() {
    compare!(i8, i128);
    compare!(i16, i64);
    compare!(i32, i32);
    compare!(i64, i16);
    compare!(i128, i8);

    let x = black_box(Inputs([0, 3, u32::MAX, 1]));
    let y = black_box(Inputs([1, 3, 0, u32::MAX]));
    unsafe {
        let signed = std::mem::transmute::<Results, [i16; 4]>(signed_lanes(x, y));
        let unsigned = std::mem::transmute::<Results, [i16; 4]>(unsigned_lanes(x, y));
        assert_eq!(signed, [-1, 0, -1, 1]);
        assert_eq!(unsigned, [-1, 0, 1, -1]);
    }
}
