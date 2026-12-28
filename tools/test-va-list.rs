//! SysV AMD64 variadic definitions, independent cursors and libc interoperability.
use std::ffi::{VaList, c_char};

unsafe extern "C" {
    fn vsnprintf(out: *mut c_char, len: usize, fmt: *const c_char, ap: VaList<'_>) -> i32;
}

#[inline(never)]
unsafe extern "C" fn mixed(first: i32, scale: f64, mut ap: ...) -> f64 {
    unsafe {
        let mut copy = ap.clone();
        let n = ap.next_arg::<i32>();
        let x = ap.next_arg::<f64>();
        let p = ap.next_arg::<*const u64>();
        let y = copy.next_arg::<i32>();
        f64::from(first + n + y) + x * scale + *p as f64
    }
}

#[inline(never)]
unsafe extern "C" fn spilled(count: usize, mut ap: ...) -> i64 {
    let mut sum = 0;
    for i in 0..count {
        unsafe {
            let x = ap.next_arg::<i64>();
            let y = ap.next_arg::<f64>();
            sum += (i as i64 + 1) * (x - y as i64);
        }
    }
    sum
}

#[inline(never)]
unsafe extern "C" fn stack_fixed(
    a: i32,
    b: i32,
    c: i32,
    d: i32,
    e: i32,
    f: i32,
    g: i32,
    mut ap: ...
) -> i32 {
    a + b + c + d + e + f + g + unsafe { ap.next_arg::<i32>() }
}

#[inline(never)]
unsafe extern "C" fn forward(out: *mut c_char, len: usize, fmt: *const c_char, ap: ...) -> i32 {
    unsafe { vsnprintf(out, len, fmt, ap) }
}

fn main() {
    // All calls supply the promoted types read by next_arg or the libc format.
    unsafe {
        let data = 17u64;
        assert_eq!(mixed(2, 3.0, -1i32, 2.5f64, &raw const data), 24.5);
        assert_eq!(stack_fixed(1, 2, 3, 4, 5, 6, 7, 8), 36);
        assert_eq!(spilled(0), 0);
        assert_eq!(
            spilled(
                10, 2i64, 1.0f64, 4i64, 2.0f64, 6i64, 3.0f64, 8i64, 4.0f64, 10i64, 5.0f64, 12i64,
                6.0f64, 14i64, 7.0f64, 16i64, 8.0f64, 18i64, 9.0f64, 20i64, 10.0f64
            ),
            385
        );
        let mut out = [0u8; 64];
        let n = forward(
            out.as_mut_ptr().cast(),
            out.len(),
            c"%d %d %d %d %.1f".as_ptr(),
            1,
            2,
            3,
            4,
            5.5f64,
        );
        assert_eq!(n, 11);
        assert_eq!(&out[..12], b"1 2 3 4 5.5\0");
    }
}
