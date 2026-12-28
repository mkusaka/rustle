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
