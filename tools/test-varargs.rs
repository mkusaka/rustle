//! Exercise SysV AMD64 and Win64 variadic calls across an assembly boundary.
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

std::arch::global_asm!(
    r#"
    .text
    .globl explicit_sysv_count
explicit_sysv_count:
    movzx eax, al
    ret

    .globl win_short
win_short:
    mov [rsp + 32], rdx
    movq rax, xmm0
    cmp rax, rcx
    jne .Lwin_mismatch
    movq rax, xmm1
    cmp rax, rdx
    jne .Lwin_mismatch
    addsd xmm0, xmm1
    ret

    .globl win_mix
win_mix:
    movq rax, xmm2
    cmp rax, r8
    jne .Lwin_mismatch
    movq rax, xmm3
    cmp rax, r9
    jne .Lwin_mismatch
    add rcx, rdx
    cvtsi2sd xmm0, rcx
    addsd xmm0, xmm2
    addsd xmm0, xmm3
    addsd xmm0, [rsp + 40]
    ret
.Lwin_mismatch:
    xorps xmm0, xmm0
    ret
"#
);

unsafe extern "win64" {
    fn win_short(x: f64, ...) -> f64;
    fn win_mix(x: i64, ...) -> f64;
}

unsafe extern "sysv64" {
    fn explicit_sysv_count(x: f64, ...) -> u32;
}

fn main() {
    let mut buffer = [0u8; 128];
    let out = buffer.as_mut_ptr().cast::<c_char>();
    let len = buffer.len();
    // All formats match the promoted argument types and the buffer is writable.
    unsafe {
        assert_eq!(explicit_sysv_count(1.0, 42, 2.0f64), 2);
        assert_eq!(win_short(1.25, 2.5f64), 3.75);
        let mixed = std::hint::black_box(win_mix as unsafe extern "win64" fn(i64, ...) -> f64);
        assert_eq!(mixed(1, 2i64, 4.0f64, 8.0f64, 16.0f64), 31.);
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
