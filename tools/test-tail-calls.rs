#![feature(explicit_tail_calls, rust_tail_cc, repr_simd)]
#![allow(incomplete_features, internal_features)]

#[inline(never)]
fn swap<T>(a: T, b: T, n: usize) -> (T, T) {
    if n == 0 {
        return (a, b);
    }
    become swap(b, a, n - 1)
}

fn main() {
    let n = std::hint::black_box(100_001);
    std::thread::Builder::new()
        .stack_size(128 * 1024)
        .spawn(move || {
            three_lanes(n);
            five_lanes(n);
            let mut out = [0; 2];
            let a = unsafe { std::mem::transmute::<[u64; 4], __m256i>([1, 2, 3, 4]) };
            let b = unsafe { std::mem::transmute::<[u64; 4], __m256i>([5, 6, 7, 8]) };
            let result = vector_a(n, a, b, &mut out);
            assert_eq!(*result, [6, 4]);
            result[1] = 42;
            assert_eq!(out, [6, 42]);
            assert_eq!(left(n, 1, 2, 3, 4, 5, 6, 7), (27, 1));
            assert_eq!(left(n - 1, 1, 2, 3, 4, 5, 6, 7), (21, 7));
            assert_eq!(line_a(n, Line([7; 8]), Line([9; 8])).0, [9; 8]);
            #[cfg(panic = "unwind")]
            {
                let hook = std::panic::take_hook();
                std::panic::set_hook(Box::new(|_| {}));
                let caught = std::panic::catch_unwind(|| left(n, 0, 2, 3, 4, 5, 6, 7));
                let aligned = std::panic::catch_unwind(|| line_a(n, Line([37; 8]), Line([0; 8])));
                std::panic::set_hook(hook);
                assert_eq!(aligned.err().unwrap().downcast_ref::<u64>(), Some(&37));
                assert_eq!(caught.unwrap_err().downcast_ref::<u64>(), Some(&7));
            }
            let high = 1u128 << 100;
            assert_eq!(rotate(n, high + 2, high + 3), high + 3);
            let x = high + 31;
            let y = (high >> 8) + 73;
            assert_eq!(spill_a(n, 1, 2, 3, 4, x, 5, 6, y), y + 2 * x + 26);
        })
        .unwrap()
        .join()
        .unwrap();
    assert_eq!(even(n, 10, 11), 11);
    assert_eq!(rotate(n, 10, 11), 11);
    assert_eq!(rotate(n, [1u64; 8], [2; 8]), [2; 8]);
    assert_eq!(
        rotate(n, String::from("first"), String::from("last")),
        "last"
    );
    assert_eq!(first(n, [1; 8], [2; 8]), [2; 8]);
    assert_eq!(virtual_call(&2, 4, 6, 8, 10, 12), 42);
    let shim: fn(_, _, _, _, _, _) -> _ = tracked;
    assert_eq!(call_tracked(1, 2, 3, 4, 5, 6), shim(1, 2, 3, 4, 5, 6));
    assert_eq!(swap(1, 2, n), (2, 1));
    assert_eq!(swap([1u64; 8], [2; 8], n), ([2; 8], [1; 8]));
    let (a, b) = swap(String::from("a"), String::from("b"), n);
    assert_eq!((a.as_str(), b.as_str()), ("b", "a"));
}

#[inline(never)]
extern "tail" fn even(n: usize, a: u32, b: u32) -> u32 {
    if n == 0 {
        return a;
    }
    let f = std::hint::black_box(odd as extern "tail" fn(usize, u32, u32) -> u32);
    become f(n - 1, b, a)
}

#[inline(never)]
extern "tail" fn odd(n: usize, a: u32, b: u32) -> u32 {
    if n == 0 {
        return a;
    }
    become even(n - 1, b, a)
}

#[inline(never)]
fn rotate<T>(n: usize, a: T, b: T) -> T {
    if n == 0 {
        return a;
    }
    let f = std::hint::black_box(reverse::<T> as fn(usize, T, T) -> T);
    become f(n - 1, b, a)
}

#[inline(never)]
fn reverse<T>(n: usize, a: T, b: T) -> T {
    if n == 0 {
        return a;
    }
    become rotate(n - 1, b, a)
}

type Payload = [u64; 8];

#[inline(never)]
extern "tail" fn first(n: usize, a: Payload, b: Payload) -> Payload {
    if n == 0 {
        return a;
    }
    become second(n - 1, b, a)
}

#[inline(never)]
extern "tail" fn second(n: usize, a: Payload, b: Payload) -> Payload {
    if n == 0 {
        return a;
    }
    become first(n - 1, b, a)
}

trait Add {
    fn sum(&self, a: usize, b: usize, c: usize, d: usize, e: usize) -> usize;
}

impl Add for usize {
    fn sum(&self, a: usize, b: usize, c: usize, d: usize, e: usize) -> usize {
        *self + a + b + c + d + e
    }
}

#[inline(never)]
fn virtual_call(value: &dyn Add, a: usize, b: usize, c: usize, d: usize, e: usize) -> usize {
    become value.sum(a, b, c, d, e)
}

#[inline(never)]
#[track_caller]
fn tracked(a: usize, b: usize, c: usize, d: usize, e: usize, f: usize) -> usize {
    a + b + c + d + e + f + std::panic::Location::caller().line() as usize
}

// The shim supplies the location without adding a seventh argument here.
#[allow(tail_call_track_caller)]
#[inline(never)]
fn call_tracked(a: usize, b: usize, c: usize, d: usize, e: usize, f: usize) -> usize {
    become tracked(a, b, c, d, e, f)
}

type StackFn = fn(usize, u64, u64, u64, u64, u64, u64, u64) -> (u64, u64);

// Mutually recursive ordinary functions must leave the two overflow
// arguments for caller cleanup, including on the nonrecursive exit.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
fn left(n: usize, a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64) -> (u64, u64) {
    if n == 0 {
        return (a + b + c + d + e + f, g);
    }
    let callee = std::hint::black_box(right as StackFn);
    become callee(n - 1, g, f, e, d, c, b, a)
}

#[inline(never)]
#[allow(clippy::too_many_arguments)]
fn right(n: usize, a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64) -> (u64, u64) {
    if n == 0 {
        if g == 0 {
            std::panic::panic_any(a);
        }
        return (a + b + c + d + e + f, g);
    }
    become left(n - 1, g, f, e, d, c, b, a)
}

// The first u128 cannot be split at R9. The second follows an odd number
// of stack words and needs a padding slot before its low half.
macro_rules! spilled {
    ($name:ident, $next:ident) => {
        #[inline(never)]
        #[allow(clippy::too_many_arguments)]
        fn $name(
            n: usize,
            a: u64,
            b: u64,
            c: u64,
            d: u64,
            x: u128,
            e: u64,
            f: u64,
            y: u128,
        ) -> u128 {
            if n == 0 {
                return x + 2 * y + u128::from(a + b + c + d + e + 2 * f);
            }
            become $next(n - 1, a, b, c, d, y, f, e, x)
        }
    };
}
spilled!(spill_a, spill_b);
spilled!(spill_b, spill_a);

#[repr(C, align(64))]
struct Line([u64; 8]);

macro_rules! aggregate {
    ($name:ident, $next:ident) => {
        #[inline(never)]
        extern "C-unwind" fn $name(n: usize, a: Line, b: Line) -> Line {
            if n == 0 {
                if a.0[0] == 0 {
                    std::panic::panic_any(b.0[7]);
                }
                return a;
            }
            become $next(n - 1, b, a)
        }
    };
}
aggregate!(line_a, line_b);
aggregate!(line_b, line_a);

// extern "tail" allows different signatures. Reorder two indirect SIMD
// values while changing their lane type and forwarding a mutable reference.
use std::arch::x86_64::{__m256d, __m256i};

#[inline(never)]
extern "tail" fn vector_a(n: usize, x: __m256i, y: __m256i, out: &mut [u64; 2]) -> &mut [u64; 2] {
    if n == 0 {
        let x = unsafe { std::mem::transmute::<__m256i, [u64; 4]>(x) };
        let y = unsafe { std::mem::transmute::<__m256i, [u64; 4]>(y) };
        *out = [x[1], y[3]];
        return out;
    }
    let a = unsafe { std::mem::transmute::<__m256i, __m256d>(y) };
    let b = unsafe { std::mem::transmute::<__m256i, __m256d>(x) };
    become vector_b(out, a, n - 1, b)
}

#[inline(never)]
extern "tail" fn vector_b(out: &mut [u64; 2], x: __m256d, n: usize, y: __m256d) -> &mut [u64; 2] {
    let a = unsafe { std::mem::transmute::<__m256d, __m256i>(x) };
    let b = unsafe { std::mem::transmute::<__m256d, __m256i>(y) };
    become vector_a(n, a, b, out)
}

// Three small integer lanes return in RAX/RDX/RCX. Five lanes use a
// hidden result pointer. Both paths need stack slots for the second vector.
macro_rules! lane_tail {
    ($case:ident, $ty:ty, $len:literal) => {
        fn $case(n: usize) {
            #[repr(simd)]
            struct V([$ty; $len]);

            #[inline(never)]
            #[allow(improper_ctypes_definitions)]
            extern "C" fn left(n: usize, x: V, y: V) -> V {
                if n == 0 {
                    return x;
                }
                become right(n - 1, y, x)
            }

            #[inline(never)]
            #[allow(improper_ctypes_definitions)]
            extern "C" fn right(n: usize, x: V, y: V) -> V {
                if n == 0 {
                    return x;
                }
                become left(n - 1, y, x)
            }

            let expected = std::array::from_fn(|i| (17 + i * 37) as $ty);
            let got = left(n, V([1; $len]), V(expected));
            // Read just the logical lanes, without referencing tail padding.
            let bits = unsafe { std::ptr::from_ref(&got).cast::<[$ty; $len]>().read() };
            assert_eq!(bits, expected);
        }
    };
}

lane_tail!(three_lanes, u16, 3);
lane_tail!(five_lanes, u8, 5);
