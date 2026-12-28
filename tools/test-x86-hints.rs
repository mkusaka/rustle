//! Inspect performance hints without executing AVX on unsupported hosts.
#![feature(core_intrinsics)]
#![allow(internal_features)]
use std::arch::x86_64::*;
use std::intrinsics::{prefetch_read_data, prefetch_write_data};

/// # Safety
/// Requires AVX support if called.
#[unsafe(no_mangle)]
#[target_feature(enable = "avx")]
pub fn x86_hints(p: *const i8) {
    std::hint::spin_loop();
    _mm256_zeroupper();
    _mm_prefetch::<_MM_HINT_NTA>(p);
    _mm_prefetch::<_MM_HINT_T2>(p);
    _mm_prefetch::<_MM_HINT_T1>(p);
    _mm_prefetch::<_MM_HINT_T0>(p);
}

#[unsafe(no_mangle)]
pub fn core_hints(p: *const i8) {
    prefetch_read_data::<_, 0>(p);
    prefetch_read_data::<_, 1>(p);
    prefetch_read_data::<_, 2>(p);
    prefetch_read_data::<_, 3>(p);
    prefetch_write_data::<_, 0>(p);
    prefetch_write_data::<_, 1>(p);
    prefetch_write_data::<_, 2>(p);
    prefetch_write_data::<_, 3>(p);
}
