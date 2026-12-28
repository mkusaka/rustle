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
    fn check_named() -> i32;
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
        assert_eq!(check_named(), 1);
        assert_eq!(call_vector(), Triple { a: 6, b: 17, c: 15 });
        assert_eq!(
            std::hint::black_box(indirect)(v, line, 7_i64, 8.0_f64, extra),
            Triple { a: 6, b: 17, c: 24 }
        );
    }
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_short(
    v: std::simd::f32x2,
    start: f64,
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f: u64,
    g: u64,
    mut args: ...
) -> i32 {
    let mut ok = v.to_array() == [1., 2.] && start == 3.;
    ok &= [a, b, c, d, e, f, g] == [1, 2, 3, 4, 5, 6, 7];
    unsafe {
        ok &= args.next_arg::<f64>() == 4.;
        ok &= args.next_arg::<u64>() == 8;
        for n in 5..=10 {
            ok &= args.next_arg::<f64>() == f64::from(n);
        }
    }
    i32::from(ok)
}

// Both register banks are exhausted before the ellipsis. The first
// optional double leaves a padding word before the 128-bit argument.
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_spilled(
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f: u64,
    g: u64,
    p: f64,
    q: f64,
    r: f64,
    s: f64,
    t: f64,
    u: f64,
    v: f64,
    w: f64,
    x: f64,
    mut args: ...
) -> i32 {
    let mut ok = [a, b, c, d, e, f, g] == [1, 2, 3, 4, 5, 6, 7];
    ok &= [p, q, r, s, t, u, v, w, x] == [1., 2., 3., 4., 5., 6., 7., 8., 9.];
    unsafe {
        ok &= args.next_arg::<f64>() == 10.;
        ok &= args.next_arg::<u128>() == (11 << 96) + 11;
        ok &= args.next_arg::<u64>() == 12;
    }
    i32::from(ok)
}
