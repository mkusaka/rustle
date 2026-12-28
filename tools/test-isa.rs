// Compile-only stdarch ABI checks. No feature-specific code is executed.
use std::arch::x86_64::*;
use std::hint::black_box;

/// # Safety
/// Execution requires CPU and OS support for all the vector instructions
/// below, including SHA512, SM3 and SM4. Only compile this probe.
#[unsafe(no_mangle)]
pub unsafe fn vector_ops(x: __m128i, y: __m128i, z: __m128i, u: __m256i, v: __m256i) {
    unsafe {
        black_box(_mm256_sha512msg1_epi64(u, x));
        black_box(_mm256_sha512msg2_epi64(u, v));
        black_box(_mm256_sha512rnds2_epi64(u, v, x));
        black_box(_mm_sm3msg1_epi32(x, y, z));
        black_box(_mm_sm3msg2_epi32(x, y, z));
        black_box(_mm_sm3rnds2_epi32::<6>(x, y, z));
        black_box(_mm_sm4key4_epi32(x, y));
        black_box(_mm_sm4rnds4_epi32(x, y));
        black_box(_mm256_sm4key4_epi32(u, v));
        black_box(_mm256_sm4rnds4_epi32(u, v));
    }
}

/// # Safety
/// Do not execute this probe. It assumes privileged Key Locker access
/// and supplies no runtime guarantees for the handle and vector buffers.
#[unsafe(no_mangle)]
pub unsafe fn kl_ops(p: *mut u8, q: *mut __m128i, a: __m128i, b: __m128i, c: __m128i, n: u32) {
    unsafe {
        _mm_loadiwkey(n, a, b, c);
        black_box(_mm_encodekey128_u32(n, a, p));
        black_box(_mm_encodekey256_u32(n, a, b, p));
        black_box(_mm_aesenc128kl_u8(q, a, p));
        black_box(_mm_aesdec128kl_u8(q, a, p));
        black_box(_mm_aesenc256kl_u8(q, a, p));
        black_box(_mm_aesdec256kl_u8(q, a, p));
        black_box(_mm_aesencwide128kl_u8(q, q, p));
        black_box(_mm_aesdecwide128kl_u8(q, q, p));
        black_box(_mm_aesencwide256kl_u8(q, q, p));
        black_box(_mm_aesdecwide256kl_u8(q, q, p));
    }
}
