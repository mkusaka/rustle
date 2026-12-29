//! Cross a GNU assembly boundary in each direction. The pinned rustc
//! classifies f128 as indirect on both x64 ABIs, including the result.
#![feature(abi_vectorcall, f16, f128)]

use std::arch::global_asm;
use std::hint::black_box;

global_asm!(
    r#"
    .text
    .globl asm_win_half
    .globl "asm_vector_half@@16"
    .type asm_win_half, @function
    .type "asm_vector_half@@16", @function
asm_win_half:
"asm_vector_half@@16":
    movd eax, xmm1
    xor eax, ecx
    movd xmm0, eax
    ret

    .globl asm_win_quad
    .globl "asm_vector_quad@@16"
    .type asm_win_quad, @function
    .type "asm_vector_quad@@16", @function
asm_win_quad:
"asm_vector_quad@@16":
    mov rax, rcx
    mov r10, [rdx]
    mov r11, [rdx + 8]
    xor r10, r8
    mov [rcx], r10
    mov [rcx + 8], r11
    ret

    .globl call_half
    .type call_half, @function
call_half:
    mov ecx, edi
    movd xmm1, esi
    sub rsp, 40
    call rdx
    add rsp, 40
    movd eax, xmm0
    movzx eax, ax
    ret

    .globl call_quad
    .type call_quad, @function
call_quad:
    mov r10, rcx
    mov r8, rdx
    mov rcx, rdi
    mov rdx, rsi
    sub rsp, 40
    call r10
    add rsp, 40
    ret
    "#
);

unsafe extern "C" {
    fn call_half(tag: u32, bits: u32, func: *const ()) -> u32;
    fn call_quad(out: *mut f128, src: *mut f128, tag: u64, func: *const ()) -> *mut f128;
}

macro_rules! check {
    ($abi:literal, $half:ident, $quad:ident) => {{
        unsafe extern $abi {
            fn $half(tag: u64, x: f16) -> f16;
            fn $quad(x: f128, tag: u64) -> f128;
        }

        #[inline(never)]
        extern $abi fn half(tag: u64, x: f16) -> f16 {
            f16::from_bits(x.to_bits() ^ tag as u16)
        }

        #[inline(never)]
        extern $abi fn quad(x: f128, tag: u64) -> f128 {
            f128::from_bits(x.to_bits() ^ u128::from(tag))
        }

        let tag = black_box(0x0123_4567_89ab_cdefu64);
        for bits in [0x8000u16, 1, 0x7e21, 0x3c00] {
            let expected = bits ^ tag as u16;
            let value = black_box(f16::from_bits(bits));
            unsafe {
                assert_eq!($half(tag, value).to_bits(), expected);
                let result = call_half(tag as u32, bits.into(), half as *const ());
                assert_eq!(result, u32::from(expected));
            }
        }
        for bits in [1u128, 1 << 127, (0x7fff_8123u128 << 96) | 0x6543, u128::MAX] {
            let expected = bits ^ u128::from(tag);
            let mut value = black_box(f128::from_bits(bits));
            let mut result = f128::from_bits(0);
            let out = &raw mut result;
            unsafe {
                assert_eq!($quad(value, tag).to_bits(), expected);
                assert_eq!(call_quad(out, &raw mut value, tag, quad as *const ()), out);
            }
            assert_eq!(result.to_bits(), expected);
        }
    }};
}

fn main() {
    check!("win64", asm_win_half, asm_win_quad);
    check!("vectorcall", asm_vector_half, asm_vector_quad);
}
