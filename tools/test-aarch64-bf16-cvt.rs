// Exercise BFCVT and lossless widening on both sides of halfway.
#![feature(f16b)]
use core::num::f16b;

#[inline(never)]
#[target_feature(enable = "bf16")]
unsafe fn narrow(x: f32) -> f16b {
    let out: u32;
    unsafe {
        core::arch::asm!(
            "bfcvt {out:h}, {x:s}",
            x = in(vreg) x,
            out = lateout(vreg) out,
            options(nostack, nomem, preserves_flags)
        );
    }
    f16b::from_bits(out as u16)
}

fn main() {
    assert!(std::arch::is_aarch64_feature_detected!("bf16"));
    for hi in 0_u32..=65535 {
        // Exact, both sides of halfway, ties to even and the last remainder.
        for lo in [0, 0x7fff, 0x8000, 0x8001, 0xffff] {
            let x = std::hint::black_box(f32::from_bits((hi << 16) | lo));
            let got = unsafe { narrow(x) };
            if x.is_nan() {
                assert!(f32::from(got).is_nan());
            } else {
                let expected = hi + u32::from(lo > 0x8000 || lo == 0x8000 && hi & 1 == 1);
                assert_eq!(got.to_bits(), expected as u16);
                assert_eq!(f32::from(got).to_bits(), expected << 16);
            }
        }
    }
    println!("327680 binary32 to bfloat16 conversions passed");
}
