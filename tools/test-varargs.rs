//! SysV AMD64 passes a variadic call's XMM argument count in %al.
use std::ffi::c_char;

// libc may only test whether %al is nonzero. Inspect the count directly
// as well, including a fixed floating-point parameter and an XMM spill.
std::arch::global_asm!(
    ".text",
    ".globl rustle_xmm_count",
    "rustle_xmm_count:",
    "movzx eax, al",
    "ret",
);
unsafe extern "C" {
    fn rustle_xmm_count(x: f32, ...) -> u32;
    fn snprintf(out: *mut c_char, size: usize, fmt: *const c_char, ...) -> i32;
}

fn main() {
    let mut buffer = [0u8; 128];
    let out = buffer.as_mut_ptr().cast::<c_char>();
    let len = buffer.len();
    // All formats match the promoted argument types and the buffer is writable.
    unsafe {
        assert_eq!(rustle_xmm_count(1.0, 42, 2.0f64), 2);
        assert_eq!(
            rustle_xmm_count(
                1.0, 2.0f64, 3.0f64, 4.0f64, 5.0f64, 6.0f64, 7.0f64, 8.0f64, 9.0f64
            ),
            8
        );

        let n = snprintf(out, len, c"%.1f %d".as_ptr(), 1.5f64, 42);
        assert_eq!(n, 6);
        assert_eq!(&buffer[..7], b"1.5 42\0");

        let call = std::hint::black_box(
            snprintf as unsafe extern "C" fn(*mut c_char, usize, *const c_char, ...) -> i32,
        );
        let n = call(out, len, c"%d %.2f".as_ptr(), 23, 2.75f64);
        assert_eq!(n, 7);
        assert_eq!(&buffer[..8], b"23 2.75\0");

        // Exhaust both register banks and spill arguments from each.
        let n = call(
            out,
            len,
            c"%d %d %d %d %.0f %.0f %.0f %.0f %.0f %.0f %.0f %.0f %.0f %d".as_ptr(),
            1,
            2,
            3,
            4,
            5.0f64,
            6.0f64,
            7.0f64,
            8.0f64,
            9.0f64,
            10.0f64,
            11.0f64,
            12.0f64,
            13.0f64,
            14,
        );
        let expected = b"1 2 3 4 5 6 7 8 9 10 11 12 13 14";
        assert_eq!(n as usize, expected.len());
        assert_eq!(&buffer[..expected.len()], expected);

        let n = snprintf(out, len, c"%d".as_ptr(), 99);
        assert_eq!(n, 2);
        assert_eq!(&buffer[..3], b"99\0");
    }
}
