#![feature(
    asm_unwind,
    c_variadic_int128,
    simd_ffi,
    portable_simd,
    f16,
    f16b,
    f128,
    x87_f80
)]
mod extended;
mod nested;
mod stack;
mod vector;

use std::ffi::VaList;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};

#[repr(C)]
#[derive(Debug, PartialEq)]
struct Triple {
    a: i64,
    b: i64,
    c: i64,
}

unsafe extern "win64" {
    fn win_large(named: f64, ...) -> Triple;
}

unsafe extern "C" {
    fn c_large(t: Triple, a: i32, b: i32, c: i32, d: i32, e: i32, f: i32, ...) -> Triple;
    fn call_rust() -> Triple;
    fn collect_vectors(args: VaList<'_>) -> i64;
    fn call_forward_vectors() -> i64;
    fn forward_list(first: i32, ...) -> i64;
}
unsafe extern "C-unwind" {
    fn c_bridge(first: i32, ...);
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_large(
    mut t: Triple,
    a: i32,
    b: i32,
    c: i32,
    d: i32,
    e: i32,
    f: i32,
    mut ap: ...
) -> Triple {
    t.a += i64::from(a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f);
    for i in 1..=10 {
        t.b += i * unsafe { ap.next_arg::<i64>() };
        t.c += i * unsafe { ap.next_arg::<f64>() as i64 };
    }
    t
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_consume(mut ap: VaList<'_>) -> i64 {
    let mut sum = 0;
    for i in 1..=6 {
        sum += i * unsafe { ap.next_arg::<i64>() };
        sum -= i * unsafe { ap.next_arg::<f64>() as i64 };
    }
    sum
}

#[unsafe(no_mangle)]
unsafe extern "C" fn rust_forward_vectors(_tag: i32, args: ...) -> i64 {
    unsafe { collect_vectors(args) }
}

static DROPS: AtomicUsize = AtomicUsize::new(0);

struct Guard;
impl Drop for Guard {
    fn drop(&mut self) {
        DROPS.fetch_add(1, SeqCst);
    }
}

#[unsafe(no_mangle)]
unsafe extern "C-unwind" fn rust_throw(first: i32, mut ap: ...) {
    let _guard = Guard;
    if first == 7 && unsafe { ap.next_arg::<f64>() } == 2.5 {
        panic!("variadic unwind");
    }
}

fn main() {
    let expected = Triple {
        a: 191,
        b: 585,
        c: 1070,
    };
    // Each pair is exactly the promoted int64_t / double read by the callee.
    unsafe {
        assert_eq!(win_large(100., 91.0f64, 585.0f64, 1070.0f64), expected);
        assert_eq!(call_rust(), expected);
        let result = c_large(
            Triple {
                a: 100,
                b: 200,
                c: 300,
            },
            1,
            2,
            3,
            4,
            5,
            6,
            1i64,
            2.0f64,
            2i64,
            4.0f64,
            3i64,
            6.0f64,
            4i64,
            8.0f64,
            5i64,
            10.0f64,
            6i64,
            12.0f64,
            7i64,
            14.0f64,
            8i64,
            16.0f64,
            9i64,
            18.0f64,
            10i64,
            20.0f64,
        );
        assert_eq!(result, expected);
        assert_eq!(
            forward_list(
                100, 1i64, 2.0f64, 2i64, 4.0f64, 3i64, 6.0f64, 4i64, 8.0f64, 5i64, 10.0f64, 6i64,
                12.0f64
            ),
            9
        );
    }

    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(|_| {}));
    let panic = std::panic::catch_unwind(|| {
        let _guard = Guard;
        unsafe { c_bridge(7, 2.5f64) }
    });
    nested::check();
    stack::check();
    vector::check();
    extended::check();
    assert_eq!(unsafe { call_forward_vectors() }, 5 * 385);
    std::panic::set_hook(previous);
    let payload = panic.expect_err("expected the C bridge to propagate the panic");
    assert_eq!(payload.downcast_ref::<&str>(), Some(&"variadic unwind"));
    assert_eq!(DROPS.load(SeqCst), 2);
}
