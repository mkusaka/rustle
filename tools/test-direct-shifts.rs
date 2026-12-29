#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;

macro_rules! check {
    ($i:ident, $u:ident) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.sshl.sat.", stringify!($i))]
            fn signed(x: $i, count: $i) -> $i;
            #[link_name = concat!("llvm.ushl.sat.", stringify!($i))]
            fn unsigned(x: $u, count: $u) -> $u;
        }
        for x in black_box([$i::MIN, $i::MIN + 1, -7, -2, -1, 0, 1, 2, 7, $i::MAX]) {
            let (mut s, mut u) = (x, x as $u);
            for n in 0..$i::BITS {
                assert_eq!(unsafe { signed(x, n as $i) }, s);
                assert_eq!(unsafe { unsigned(x as $u, n as $u) }, u);
                s = s.saturating_mul(2);
                u = u.saturating_mul(2);
            }
        }
    }};
}

#[repr(simd)]
#[derive(Clone, Copy)]
struct V([u32; 4]);

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.sshl.sat.v4i32"]
    fn ss(x: V, n: V) -> V;
    #[link_name = "llvm.ushl.sat.v4i32"]
    fn us(x: V, n: V) -> V;
}

fn main() {
    check!(i8, u8);
    check!(i16, u16);
    check!(i32, u32);
    check!(i64, u64);
    check!(i128, u128);
    let x = black_box(V([u32::MAX, 1, 0xc0000000, 7]));
    let n = black_box(V([31, 31, 2, 0]));
    unsafe {
        let s: [u32; 4] = std::mem::transmute(ss(x, n));
        let u: [u32; 4] = std::mem::transmute(us(x, n));
        assert_eq!(s, [0x80000000, 0x7fffffff, 0x80000000, 7]);
        assert_eq!(u, [u32::MAX, 0x80000000, u32::MAX, 7]);
    }
}
