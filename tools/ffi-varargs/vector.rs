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

type One = std::simd::Simd<u64, 1>;

#[derive(Clone, Copy)]
#[repr(C)]
struct Single {
    v: One,
}

#[unsafe(no_mangle)]
extern "C" fn rust_one(a: One, b: Single, n: u64) -> One {
    One::from_array([a.to_array()[0] ^ b.v.to_array()[0] ^ n])
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_one_args(first: One, mut args: ...) -> u64 {
    let n = unsafe { args.next_arg::<u64>() };
    let x = unsafe { args.next_arg::<f64>() };
    first.to_array()[0] ^ n ^ x.to_bits()
}

#[unsafe(no_mangle)]
extern "C" fn rust_single(a: Single, b: Single) -> Single {
    Single { v: a.v - b.v }
}

unsafe extern "C" {
    fn c_single(a: Single, b: Single) -> Single;
    fn c_one(a: One, b: Single, n: u64) -> One;
    fn check_one_args() -> u64;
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

// Exercise the same eight-byte value through Rust and the Fn call shim.
// Arithmetic must operate on integer lanes even for NaN-shaped bit patterns.
#[inline(never)]
fn apply_one(op: &dyn Fn(One) -> One, value: One) -> One {
    op(value)
}

pub fn check() {
    let mask = std::hint::black_box(0x8000_0000_0000_003du64);
    let op = |x: One| ((x + One::splat(5)) * One::splat(3)) ^ One::splat(mask);
    for value in [0u64, u64::MAX, 0x7ff0_0000_0000_0001, 0xfff8_0000_0000_0021] {
        let expected = value.wrapping_add(5).wrapping_mul(3) ^ mask;
        let lane = One::splat(std::hint::black_box(value));
        assert_eq!(apply_one(std::hint::black_box(&op), lane).to_array(), [expected]);
    }

    let v = unsafe { transmute::<[i64; 2], __m128i>([2, 4]) };
    let line = CacheLine { lo: 5, hi: 6 };
    let extra = CacheLine { lo: 7, hi: 9 };
    let indirect: unsafe extern "C" fn(__m128i, CacheLine, ...) -> Triple = c_vector;
    unsafe {
        let bits = 0xfff8_0000_0000_0021u64;
        let first = One::from_array([bits]);
        let second = Single { v: One::from_array([61]) };
        let expected = (bits + 4) ^ 61 ^ 5 ^ (1u64 << 63);
        assert_eq!(c_one(first, second, 4).to_array(), [expected]);
        let one_indirect: unsafe extern "C" fn(One, Single, u64) -> One = c_one;
        assert_eq!(std::hint::black_box(one_indirect)(first, second, 4).to_array(), [expected]);
        assert_eq!(c_single(Single { v: first }, second).v.to_array(), [61u64.wrapping_sub(bits)]);
        assert_eq!(check_one_args(), bits ^ 45 ^ 7f64.to_bits());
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
