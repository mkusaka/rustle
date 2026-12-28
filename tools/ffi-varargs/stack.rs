//! SysV register exhaustion and differently aligned by-value arguments.
#[derive(Clone, Copy)]
#[repr(C, align(16))]
struct Pair {
    lo: u64,
    hi: u64,
}
#[derive(Clone, Copy)]
#[repr(C, packed)]
struct Packed {
    hi: u8,
    lo: u64,
}

unsafe extern "C" {
    fn c_wide(a: u64, b: u64, c: u64, d: u64, e: u64, x: u128, z: u64) -> u128;
    fn c_pair(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, x: Pair, z: u64) -> u64;
    fn c_packed(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, x: Packed, z: u64) -> u64;
    fn check_stack_args() -> i32;
}

#[unsafe(no_mangle)]
extern "C" fn rust_wide(a: u64, b: u64, c: u64, d: u64, e: u64, x: u128, z: u64) -> u128 {
    x + u128::from(a + 2 * b + 3 * c + 4 * d + 5 * e + z)
}
#[unsafe(no_mangle)]
extern "C" fn rust_pair(
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f: u64,
    g: u64,
    x: Pair,
    z: u64,
) -> u64 {
    a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + x.lo + 11 * x.hi + z
}
#[unsafe(no_mangle)]
extern "C" fn rust_packed(
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f: u64,
    g: u64,
    x: Packed,
    z: u64,
) -> u64 {
    a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + x.lo + 11 * u64::from(x.hi) + z
}

pub fn check() {
    let x = (0x1234_5678u128 << 64) + 0x600;
    check_extra(x);
    let pair = Pair { lo: 10, hi: 11 };
    let packed = Packed { hi: 11, lo: 10 };
    unsafe {
        assert_eq!(c_wide(1, 2, 3, 4, 5, x, 8), x + 63);
        let indirect: unsafe extern "C" fn(u64, u64, u64, u64, u64, u128, u64) -> u128 = c_wide;
        assert_eq!(std::hint::black_box(indirect)(1, 2, 3, 4, 5, x, 8), x + 63);
        assert_eq!(c_pair(1, 2, 3, 4, 5, 6, 7, pair, 8), 279);
        assert_eq!(c_packed(1, 2, 3, 4, 5, 6, 7, packed, 8), 279);
        assert_eq!(check_stack_args(), 0);
    }
}

#[derive(Clone, Copy)]
#[repr(C, align(32))]
struct Aligned {
    lo: u64,
    hi: u64,
}

#[derive(Clone, Copy)]
#[repr(C, align(64))]
struct CacheLine {
    lo: u64,
    hi: u64,
}

unsafe extern "C" {
    fn c_mixed(
        a: u64,
        b: u64,
        c: u64,
        d: u64,
        e: u64,
        f0: f64,
        f1: f64,
        f2: f64,
        f3: f64,
        f4: f64,
        f5: f64,
        f6: f64,
        f7: f64,
        f8: f64,
        x: u128,
        ...
    ) -> u128;
    fn check_mixed(x: u128) -> u128;
    fn c_aligned(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, x: Aligned, z: u64)
    -> u64;
    fn check_aligned() -> u64;
    fn c_stack_mask(x: CacheLine) -> usize;
}
unsafe extern "C-unwind" {
    fn c_cacheline(x: CacheLine, callback: extern "C-unwind" fn(usize) -> usize) -> u64;
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_mixed(
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f0: f64,
    f1: f64,
    f2: f64,
    f3: f64,
    f4: f64,
    f5: f64,
    f6: f64,
    f7: f64,
    f8: f64,
    x: u128,
    mut ap: ...
) -> u128 {
    let first = unsafe { ap.next_arg::<u64>() };
    let second = unsafe { ap.next_arg::<u64>() };
    x + u128::from(
        a + 2 * b
            + 3 * c
            + 4 * d
            + 5 * e
            + (f0 + f1 + f2 + f3 + f4 + f5 + f6 + f7 + f8) as u64
            + first
            + 2 * second,
    )
}

#[unsafe(no_mangle)]
extern "C" fn rust_aligned(
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f: u64,
    g: u64,
    x: Aligned,
    z: u64,
) -> u64 {
    a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + x.lo + 11 * x.hi + z
}

fn check_extra(x: u128) {
    extern "C-unwind" fn echo(x: usize) -> usize {
        x
    }
    extern "C-unwind" fn fail(x: usize) -> usize {
        std::panic::panic_any(x)
    }
    let pair = Aligned { lo: 10, hi: 11 };
    let line = CacheLine { lo: 10, hi: 11 };
    unsafe {
        assert_eq!(
            c_mixed(
                1, 2, 3, 4, 5, 1., 2., 3., 4., 5., 6., 7., 8., 9., x, 7_u64, 8_u64
            ),
            x + 123
        );
        assert_eq!(check_mixed(x), x + 123);
        assert_eq!(c_aligned(1, 2, 3, 4, 5, 6, 7, pair, 8), 279);
        assert_eq!(check_aligned(), 279);
        assert_eq!(c_stack_mask(line), 0);
        assert_eq!(c_cacheline(line, echo), 131);
    }
    let error = std::panic::catch_unwind(|| unsafe { c_cacheline(line, fail) }).unwrap_err();
    assert_eq!(error.downcast_ref::<usize>(), Some(&131));
}
