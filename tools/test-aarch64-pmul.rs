// Exhaust every pair of input bytes for both NEON polynomial vector widths.
use std::arch::aarch64::*;
use std::hint::black_box;
use std::io::Write;
use std::mem::transmute;

fn main() {
    let mut out = Vec::with_capacity(65536);
    for x in 0..=u8::MAX {
        for y in (0..=u8::MAX).step_by(16) {
            let a = black_box([x; 16]);
            let b = black_box(std::array::from_fn::<u8, 16, _>(|i| y + i as u8));
            unsafe {
                let wide: [u8; 16] = transmute(vmulq_p8(transmute(a), transmute(b)));
                for j in [0, 8] {
                    let aa: [u8; 8] = a[j..j + 8].try_into().unwrap();
                    let bb: [u8; 8] = b[j..j + 8].try_into().unwrap();
                    let narrow: [u8; 8] = transmute(vmul_p8(transmute(aa), transmute(bb)));
                    assert_eq!(wide[j..j + 8], narrow);
                }
                out.extend_from_slice(&wide);
            }
        }
    }
    std::io::stdout().write_all(&out).unwrap();
}
