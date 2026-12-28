#![feature(simd_ffi, explicit_tail_calls)]
#![allow(incomplete_features)]
#![allow(improper_ctypes, improper_ctypes_definitions)]

#[cfg(not(target_feature = "avx512f"))]
use std::arch::x86_64::__m256i as V;
#[cfg(target_feature = "avx512f")]
use std::arch::x86_64::__m512i as V;
const N: usize = size_of::<V>() / 8;

#[derive(Clone, Copy)]
#[repr(C, align(64))]
pub struct Line {
    a: u64,
    b: u64,
}

#[repr(C)]
pub struct Wrapped(V);

#[unsafe(no_mangle)]
pub extern "C" fn rust_identity(a: Wrapped) -> Wrapped {
    a
}

#[unsafe(no_mangle)]
pub extern "C" fn rust_swap(x: f64, a: V, line: Line, b: V, n: u64) -> V {
    let mut output = unsafe { std::mem::transmute::<V, [u64; N]>(b) };
    let input = unsafe { std::mem::transmute::<V, [u64; N]>(a) };
    output[1] += input[0] + x as u64 + line.a + line.b + n;
    unsafe { std::mem::transmute::<[u64; N], V>(output) }
}

#[unsafe(no_mangle)]
pub extern "C" fn rust_spill(a: V, b: V, c: V, d: V, e: V, f: V, g: V, h: V, i: V, n: u64) -> V {
    let mut value = n;
    for v in [a, b, c, d, e, f, g, h, i] {
        let lanes = unsafe { std::mem::transmute::<V, [u64; N]>(v) };
        value = value * 10 + lanes[N - 1];
    }
    vector(value)
}

fn vector(n: u64) -> V {
    unsafe { std::mem::transmute::<[u64; N], V>([n; N]) }
}

#[inline(never)]
extern "C-unwind" fn fail(input: V) -> V {
    std::panic::panic_any(unsafe { std::mem::transmute::<V, [u64; N]>(input) }[N - 1])
}

unsafe extern "C" {
    fn c_wrapped(v: Wrapped) -> Wrapped;
    fn c_spill(a: V, b: V, c: V, d: V, e: V, f: V, g: V, h: V, i: V, n: u64) -> V;
    fn c_roundtrip(x: f64, a: V, line: Line, b: V, n: u64) -> V;
}

fn main() {
    tail();
    assert_eq!(unsafe { c_check_aggregate() }, 45 + 1 + 3 * 9 + 4);
    let a = unsafe { std::mem::transmute::<[u64; N], V>([11; N]) };
    let b = unsafe { std::mem::transmute::<[u64; N], V>([21; N]) };
    let result = unsafe {
        c_spill(
            vector(1),
            vector(2),
            vector(3),
            vector(4),
            vector(5),
            vector(6),
            vector(7),
            vector(8),
            vector(9),
            3,
        )
    };
    assert_eq!(
        unsafe { std::mem::transmute::<V, [u64; N]>(result) },
        [3987654321; N]
    );
    let panic_fn: extern "C-unwind" fn(V) -> V = fail;
    let hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(|_| {}));
    let panic = std::panic::catch_unwind(|| std::hint::black_box(panic_fn)(b));
    std::panic::set_hook(hook);
    assert_eq!(panic.unwrap_err().downcast_ref::<u64>(), Some(&21));
    let wrapped = unsafe { c_wrapped(Wrapped(a)) };
    assert_eq!(
        unsafe { std::mem::transmute::<V, [u64; N]>(wrapped.0) },
        [11; N]
    );
    let line = Line { a: 7, b: 13 };
    let mut expected = [32; N];
    expected[0] += 10;
    expected[1] += 21 + 3 + 7 + 13 + 17;
    expected[N - 1] += 30;
    unsafe {
        for result in [
            c_roundtrip(3., a, line, b, 17),
            std::hint::black_box(c_roundtrip as unsafe extern "C" fn(f64, V, Line, V, u64) -> V)(
                3., a, line, b, 17,
            ),
        ] {
            assert_eq!(std::mem::transmute::<V, [u64; N]>(result), expected);
        }
    }
}

// Each wide ABI entry has an assembly frame of its own. Both direct and
// indirect become must retire that frame as well as the Rust body.
macro_rules! tail_vector {
    ($name:ident, $target:ident) => {
        #[inline(never)]
        extern "C-unwind" fn $name(n: usize, a: V, line: Line, b: V) -> V {
            if n == 0 {
                if line.a == 0 {
                    std::panic::panic_any(line.b);
                }
                return a;
            }
            become $target(n - 1, b, line, a)
        }
    };
}
tail_vector!(left, right);
tail_vector!(right, left);

macro_rules! tail_scalar {
    ($name:ident, $target:ident) => {
        #[inline(never)]
        extern "C" fn $name(n: usize, x: f64, a: V, b: V) -> u64 {
            if n == 0 {
                let lanes = unsafe { std::mem::transmute::<V, [u64; N]>(a) };
                return lanes[N - 1] + x as u64;
            }
            let f = std::hint::black_box($target as extern "C" fn(usize, f64, V, V) -> u64);
            become f(n - 1, x, b, a)
        }
    };
}
tail_scalar!(low, high);
tail_scalar!(high, low);

fn tail() {
    std::thread::Builder::new()
        .stack_size(128 * 1024)
        .spawn(|| {
            let n = std::hint::black_box(100_001);
            let line = Line { a: 1, b: 2 };
            let out = left(n, vector(7), line, vector(13));
            assert_eq!(unsafe { std::mem::transmute::<V, [u64; N]>(out) }, [13; N]);
            assert_eq!(low(n, 3., vector(7), vector(13)), 16);
            let old = std::panic::take_hook();
            std::panic::set_hook(Box::new(|_| {}));
            let err =
                std::panic::catch_unwind(|| left(n, vector(7), Line { a: 0, b: 53 }, vector(13)));
            std::panic::set_hook(old);
            assert_eq!(err.unwrap_err().downcast_ref::<u64>(), Some(&53));
        })
        .unwrap()
        .join()
        .unwrap();
}

#[repr(C)]
pub union Overlay {
    bits: V,
    first: f64,
}
#[repr(C)]
pub struct Pair(V, V);

unsafe extern "C" {
    fn c_check_aggregate() -> u64;
    fn c_aggregate(
        a: Overlay,
        b: Overlay,
        c: Overlay,
        d: Overlay,
        e: Overlay,
        f: Overlay,
        g: Overlay,
        h: Overlay,
        i: Overlay,
        pair: Pair,
    ) -> Overlay;
}

#[unsafe(no_mangle)]
pub extern "C" fn rust_aggregate(
    a: Overlay,
    b: Overlay,
    c: Overlay,
    d: Overlay,
    e: Overlay,
    f: Overlay,
    g: Overlay,
    h: Overlay,
    i: Overlay,
    pair: Pair,
) -> Overlay {
    unsafe { c_aggregate(i, h, g, f, e, d, c, b, a, Pair(pair.1, pair.0)) }
}
