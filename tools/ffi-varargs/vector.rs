//! Exercise both directions of the XMM + aligned stack + sret ABI.
use super::Triple;
use std::arch::x86_64::__m128i;
use std::mem::transmute;

#[derive(Clone, Copy)]
#[repr(C, align(64))]
struct CacheLine {
    lo: u64,
    hi: u64,
}

unsafe extern "C" {
    fn c_vector(v: __m128i, x: CacheLine, ...) -> Triple;
    fn call_vector() -> Triple;
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_vector(v: __m128i, x: CacheLine, mut ap: ...) -> Triple {
    let lanes = unsafe { transmute::<__m128i, [i64; 2]>(v) };
    let n = unsafe { ap.next_arg::<i64>() };
    let f = unsafe { ap.next_arg::<f64>() };
    Triple {
        a: lanes[0] + lanes[1],
        b: (x.lo + 2 * x.hi) as i64,
        c: n + f as i64,
    }
}

pub fn check() {
    let v = unsafe { transmute::<[i64; 2], __m128i>([2, 4]) };
    let line = CacheLine { lo: 5, hi: 6 };
    let extra = CacheLine { lo: 7, hi: 9 };
    let indirect: unsafe extern "C" fn(__m128i, CacheLine, ...) -> Triple = c_vector;
    unsafe {
        assert_eq!(call_vector(), Triple { a: 6, b: 17, c: 15 });
        assert_eq!(
            std::hint::black_box(indirect)(v, line, 7_i64, 8.0_f64, extra),
            Triple { a: 6, b: 17, c: 24 }
        );
    }
}
