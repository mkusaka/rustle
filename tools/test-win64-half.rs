//! Fixed Win64 half arguments in a variadic call use positional XMM/GPR
//! pairs. Check low bits only. Later fixed and unnamed arguments use
//! eight-byte slots after the home area.
#![feature(f16)]

use std::arch::global_asm;
use std::hint::black_box;

unsafe extern "win64" {
    fn inspect_halves(tag: u64, a: f16, b: f64, c: f16, d: f16, ...) -> u64;
}

global_asm!(
    r#"
    .text
    .globl inspect_halves
    .type inspect_halves, @function
inspect_halves:
    xor eax, eax
    cmp rcx, 0x3456
    jne 2f
    movd r10d, xmm1
    cmp r10w, 0x8000
    jne 2f
    cmp dx, r10w
    jne 2f
    movq r10, xmm2
    cmp r8, r10
    jne 2f
    mov r11, 0x3ff0000000000000
    cmp r10, r11
    jne 2f
    movd r10d, xmm3
    cmp r10w, 0x7e13
    jne 2f
    cmp r9w, r10w
    jne 2f
    cmp word ptr [rsp + 40], 1
    jne 2f
    mov rax, [rsp + 48]
2:
    ret
    .size inspect_halves, .-inspect_halves
    "#
);

type Inspect = unsafe extern "win64" fn(u64, f16, f64, f16, f16, ...) -> u64;

fn main() {
    let a = black_box(f16::from_bits(0x8000));
    let c = black_box(f16::from_bits(0x7e13));
    let d = black_box(f16::from_bits(1));
    let marker = 0xfedc_ba98_7654_3210u64;
    let indirect = black_box(inspect_halves as Inspect);
    unsafe {
        assert_eq!(inspect_halves(0x3456, a, 1.0, c, d, marker), marker);
        assert_eq!(indirect(0x3456, a, 1.0, c, d, marker), marker);
    }
}
