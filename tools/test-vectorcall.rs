//! Exercise both directions across an independent x86-64 ELF assembly boundary.
#![feature(abi_vectorcall, simd_ffi, portable_simd)]

use std::arch::{asm, global_asm, x86_64::__m128};
use std::hint::black_box;

#[derive(Clone, Copy)]
#[repr(C)]
pub struct Pair(u8, u16);

#[unsafe(no_mangle)]
pub extern "vectorcall" fn rust_pair(pair: Pair, x: u32) -> u64 {
    ((pair.0 as u64) << 48) | ((pair.1 as u64) << 32) | x as u64
}

global_asm!(
    r#"
    .text
    .globl "asm_mix@@56"
    .type "asm_mix@@56", @function
"asm_mix@@56":
    mov rax, rcx
    add rax, rdx
    add rax, r8
    add rax, r9
    cvttss2si r10, xmm4
    add rax, r10
    cvttsd2si r10, xmm5
    add rax, r10
    add rax, [rsp + 24]
    ret

    .globl "asm_vector@@72"
    .type "asm_vector@@72", @function
"asm_vector@@72":
    mov rax, [rsp + 24]
    movups xmm0, [rax]
    addps xmm0, xmm3
    ret

    .globl asm_win_short
    .type asm_win_short, @function
asm_win_short:
    movaps xmm0, [rdx]
    ret

    .globl asm_win
    .type asm_win, @function
asm_win:
    mov [rsp + 32], rcx
    mov rax, [rsp + 40]
    vmovaps ymm0, [rdx]
    vaddps ymm0, ymm0, [rax]
    ret

    .globl call_pair
    .type call_pair, @function
call_pair:
    mov ecx, 0x12340056
    mov edx, 0x789abcde
    jmp "rust_pair@@16"
"#
);

unsafe extern "vectorcall" {
    #[allow(improper_ctypes)]
    fn asm_vector(a: u64, b: u64, c: u64, d: __m128, e: u64, f: u64, g: __m128) -> __m128;
    fn asm_mix(a: u64, b: u64, c: u64, d: u64, e: f32, f: f64, g: u64) -> u64;
}
#[allow(improper_ctypes)]
unsafe extern "win64" {
    fn asm_win_short(tag: u64, value: std::simd::u8x4) -> std::simd::u8x4;
    fn asm_win(
        a: u64,
        b: std::arch::x86_64::__m256,
        c: u64,
        d: u64,
        e: std::arch::x86_64::__m256,
    ) -> std::arch::x86_64::__m256;
}

#[allow(improper_ctypes_definitions)]
#[inline(never)]
#[target_feature(enable = "avx")]
unsafe extern "win64" fn win_wide(x: std::arch::x86_64::__m256) -> std::arch::x86_64::__m256 {
    // SAFETY: Win64 passes aligned vector copies by pointer and reserves
    // four home slots before the fifth argument. AVX is enabled here.
    unsafe { asm_win(1, x, 3, 4, x) }
}

unsafe extern "C" {
    fn call_pair() -> u64;
}

#[repr(C)]
#[derive(PartialEq, Debug, Copy, Clone)]
struct Wide([u64; 5]);

#[inline(never)]
extern "vectorcall" fn rotate(mut value: Wide) -> Wide {
    value.0.rotate_left(1);
    value
}

fn main() {
    if is_x86_feature_detected!("avx512f") {
        // SAFETY: Runtime dispatch checks the CPU feature.
        unsafe { test_spilled() };
    }
    if is_x86_feature_detected!("avx") {
        // SAFETY: Runtime dispatch checks the CPU feature.
        unsafe { test_wide() };
    }
    // SAFETY: The assembly functions implement their declared ABI.
    unsafe {
        let packed = std::simd::u8x4::from_array([3, 7, 9, 11]);
        assert_eq!(asm_win_short(1, packed), packed);
        let mix = black_box(asm_mix);
        assert_eq!(mix(1, 2, 4, 8, 16., 32., 64), 127);
        assert_eq!(call_pair(), 0x0056_1234_789a_bcde);
        use std::arch::x86_64::{_mm_setr_ps, _mm_storeu_ps};
        let x = _mm_setr_ps(1., 2., 3., 4.);
        let y = _mm_setr_ps(5., 6., 7., 8.);
        let mut sum = [0f32; 4];
        _mm_storeu_ps(sum.as_mut_ptr(), asm_vector(1, 2, 3, x, 5, 6, y));
        assert_eq!(sum, [6., 8., 10., 12.]);
        let address: usize;
        asm!("lea {}, [rip + {}]", out(reg) address, sym rust_pair, options(nostack, nomem));
        assert_eq!(address, rust_pair as *const () as usize);
    }
    assert_eq!(
        black_box(rotate)(Wide([1, 2, 3, 4, 5])),
        Wide([2, 3, 4, 5, 1])
    );
}

#[allow(improper_ctypes_definitions)]
#[inline(never)]
#[target_feature(enable = "avx")]
unsafe extern "vectorcall" fn wide(
    _: u64,
    x: std::arch::x86_64::__m256,
) -> std::arch::x86_64::__m256 {
    x
}

#[target_feature(enable = "avx")]
unsafe fn test_wide() {
    use std::arch::x86_64::{_mm256_setr_ps, _mm256_storeu_ps};
    let value = _mm256_setr_ps(1., 2., 3., 4., 5., 6., 7., 8.);
    let mut result = [0f32; 8];
    // SAFETY: AVX is enabled. The output has exactly eight f32 lanes.
    unsafe { _mm256_storeu_ps(result.as_mut_ptr(), black_box(wide)(0, value)) };
    assert_eq!(result, [1., 2., 3., 4., 5., 6., 7., 8.]);
    // SAFETY: Same AVX guard and eight-lane output as above.
    unsafe { _mm256_storeu_ps(result.as_mut_ptr(), win_wide(black_box(value))) };
    assert_eq!(result, [2., 4., 6., 8., 10., 12., 14., 16.]);
}

#[allow(improper_ctypes_definitions)]
#[inline(never)]
#[target_feature(enable = "avx512f")]
unsafe extern "vectorcall" fn spilled(
    _: u64,
    _: u64,
    _: u64,
    _: u64,
    _: u64,
    _: std::arch::x86_64::__m512,
    last: std::arch::x86_64::__m512,
) -> std::arch::x86_64::__m512 {
    last
}

#[target_feature(enable = "avx512f")]
unsafe fn test_spilled() {
    use std::arch::x86_64::{_mm512_set1_ps, _mm512_storeu_ps};
    let first = _mm512_set1_ps(3.);
    let last = _mm512_set1_ps(7.);
    let mut result = [0f32; 16];
    // SAFETY: AVX-512F is enabled and all sixteen lanes fit the output.
    unsafe {
        let value = spilled(1, 2, 3, 4, 5, first, black_box(last));
        _mm512_storeu_ps(result.as_mut_ptr(), value);
    }
    assert_eq!(result, [7.; 16]);
}
