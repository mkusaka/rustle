//! Compile and run directly with the backend being checked on x86-64.
use std::arch::x86_64::*;

fn check(a: &[u16], b: &[u16], signed: &[u16], unsigned: &[u16]) {
    for i in 0..a.len() {
        let (x, y) = (a[i], b[i]);
        let s = i32::from(x as i16) * i32::from(y as i16);
        let u = u32::from(x) * u32::from(y);
        assert_eq!(signed[i], (s >> 16) as u16, "signed {x:#x} * {y:#x}");
        assert_eq!(unsigned[i], (u >> 16) as u16, "unsigned {x:#x} * {y:#x}");
    }
}

fn sse2(a: &[u16; 16], b: &[u16; 16]) {
    let mut signed = [0u16; 16];
    let mut unsigned = [0u16; 16];
    for i in [0, 8] {
        // SAFETY: SSE2 is baseline on x86-64. Each half holds 16 bytes.
        unsafe {
            let x = _mm_loadu_si128(a[i..].as_ptr().cast());
            let y = _mm_loadu_si128(b[i..].as_ptr().cast());
            _mm_storeu_si128(signed[i..].as_mut_ptr().cast(), _mm_mulhi_epi16(x, y));
            _mm_storeu_si128(unsigned[i..].as_mut_ptr().cast(), _mm_mulhi_epu16(x, y));
        }
    }
    check(a, b, &signed, &unsigned);
}

#[target_feature(enable = "avx2")]
unsafe fn avx2(a: &[u16; 16], b: &[u16; 16]) {
    let mut signed = [0u16; 16];
    let mut unsigned = [0u16; 16];
    // SAFETY: All arrays hold exactly 32 bytes. No alignment is required.
    unsafe {
        let x = _mm256_loadu_si256(a.as_ptr().cast());
        let y = _mm256_loadu_si256(b.as_ptr().cast());
        _mm256_storeu_si256(signed.as_mut_ptr().cast(), _mm256_mulhi_epi16(x, y));
        _mm256_storeu_si256(unsigned.as_mut_ptr().cast(), _mm256_mulhi_epu16(x, y));
    }
    check(a, b, &signed, &unsigned);
}

fn main() {
    let values = std::hint::black_box([
        0, 1, 2, 3, 255, 256, 257, 0x4000, 0x5555, 0x7ffe, 0x7fff, 0x8000, 0x8001, 0xaaaa, 0xfffe,
        0xffff,
    ]);
    let mut rhs = values;
    let has_avx2 = is_x86_feature_detected!("avx2");
    // Every ordered pair occurs once, including signed MIN * MIN and -1 * MAX.
    for _ in 0..values.len() {
        sse2(&values, &rhs);
        if has_avx2 {
            // SAFETY: AVX2 is available at runtime.
            unsafe { avx2(&values, &rhs) };
        }
        rhs.rotate_left(1);
    }
    println!(
        "mulhi SSE2 passed, AVX2 {}",
        if has_avx2 { "passed" } else { "skipped" }
    );
}
