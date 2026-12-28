//! Compile all mask transfers even when the test runner lacks AVX-512.
use std::arch::asm;

#[target_feature(enable = "avx512f")]
unsafe fn narrow(mut byte: u8, word: u16) -> (u8, u16) {
    let result: u16;
    unsafe {
        asm!(
            "knotw {byte}, {byte}",
            "knotw {out}, {word}",
            byte = inout(kreg) byte, word = in(kreg) word, out = lateout(kreg) result,
            options(nostack, preserves_flags),
        );
    }
    (byte, result)
}

#[target_feature(enable = "avx512bw")]
unsafe fn wide(mut low: u32, mut high: u64) -> (u32, u64) {
    unsafe {
        asm!(
            "knotd k3, k3", "knotq k5, k5",
            inout("k3") low, inout("k5") high,
            options(nostack, preserves_flags),
        );
    }
    (low, high)
}

fn main() {
    if is_x86_feature_detected!("avx512f") {
        let result = unsafe { narrow(0x53, 0xa123) };
        assert_eq!(result, (!0x53, !0xa123));
    }
    if is_x86_feature_detected!("avx512f") && is_x86_feature_detected!("avx512bw") {
        let result = unsafe { wide(0x1234_5678, 0x5678_abcd_1234_9876) };
        assert_eq!(result, (!0x1234_5678, !0x5678_abcd_1234_9876));
    }
}
