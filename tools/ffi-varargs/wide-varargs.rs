#![feature(simd_ffi)]
#![allow(improper_ctypes, improper_ctypes_definitions)]

// SysV AMD64 uses a YMM/ZMM register for a named vector and the aligned
// overflow area for an unnamed one. GCC checks both directions here.
#[cfg(not(target_feature = "avx512f"))]
use std::arch::x86_64::__m256i as V;
#[cfg(target_feature = "avx512f")]
use std::arch::x86_64::__m512i as V;
const N: usize = size_of::<V>() / 8;

#[repr(C, align(64))]
pub struct Line {
    a: u64,
    b: u64,
}

unsafe extern "C" {
    fn c_variadic(x: V, n: u64, ...) -> V;
    fn c_fixed() -> V;
}

/// # Safety
/// Supply ten alternating pairs of uint64_t and double after the named arguments.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rust_variadic(x: V, line: Line, mut args: ...) -> V {
    let mut out = unsafe { std::mem::transmute::<V, [u64; N]>(x) };
    out[0] += line.a;
    out[1] += line.b;
    for _ in 0..10 {
        out[2] += unsafe { args.next_arg::<u64>() };
        out[3] += unsafe { args.next_arg::<f64>() } as u64;
    }
    unsafe { std::mem::transmute::<[u64; N], V>(out) }
}

fn main() {
    unsafe {
        let value = std::mem::transmute::<V, [u64; N]>(c_fixed());
        assert_eq!(value[..4], [7, 11, 58, 59]);
        let a = std::mem::transmute::<[u64; N], V>([23; N]);
        let b = std::mem::transmute::<[u64; N], V>([31; N]);
        let result = c_variadic(a, 17, b, 13.0, 19u64);
        let lanes = std::mem::transmute::<V, [u64; N]>(result);
        assert_eq!(lanes[0], 23 + 31 + 17);
        assert_eq!(lanes[1], 23 + 31 + 13);
        assert_eq!(lanes[N - 1], 23 + 31 + 19);
    }
}
