//! Inspect performance hints without executing AVX on unsupported hosts.
#![feature(core_intrinsics, link_llvm_intrinsics)]
#![cfg_attr(local_write, feature(prfchw_target_feature))]
#![allow(internal_features)]
use std::arch::x86_64::*;
use std::intrinsics::{prefetch_read_data, prefetch_write_data};

// Keep the original four-argument prefetch spelling and pointer type.
// The 1.102 nightly requires the LLVM intrinsic ABI for llvm.* names.
unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.prefetch"]
    fn legacy(ptr: *mut i8, write: i32, locality: i32, cache: i32);
}

#[unsafe(no_mangle)]
pub fn legacy_hints(ptr: *mut i8) {
    // SAFETY: A prefetch hint does not dereference the supplied pointer.
    unsafe {
        legacy(ptr, 0, 0, 1);
        legacy(ptr, 0, 1, 1);
        legacy(ptr, 0, 2, 1);
        legacy(ptr, 0, 3, 1);
    }
}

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
    // Bit 2 of the strategy is the write intent.
    _mm_prefetch::<4>(p);
    _mm_prefetch::<5>(p);
    _mm_prefetch::<6>(p);
    _mm_prefetch::<7>(p);
}

#[unsafe(no_mangle)]
#[cfg_attr(local_write, target_feature(enable = "prfchw"))]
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
