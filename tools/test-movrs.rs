// Compile-only. Never execute supervisor or CPU-specific instructions here.
#![feature(movrs_target_feature)]
use std::arch::x86_64::*;

/// # Safety
/// Execution requires MOVRS and a pointer valid for every load through
/// `p`, including the eight-byte load. Only compile this probe.
#[unsafe(no_mangle)]
#[target_feature(enable = "movrs")]
pub unsafe fn loads(p: *const u8) -> (i8, i16, i32, i64) {
    _m_prefetchrs(p);
    unsafe {
        (
            _movrs_i8(p.cast()),
            _movrs_i16(p.cast()),
            _movrs_i32(p.cast()),
            _movrs_i64(p.cast()),
        )
    }
}

/// # Safety
/// Do not execute this probe. It assumes supervisor privileges, a valid
/// aligned state area and valid processor-specific control values.
#[unsafe(no_mangle)]
#[target_feature(enable = "xsaves,xsave")]
pub unsafe fn state(p: *mut u8, index: u32, mask: u64) {
    unsafe {
        _xsaves(p, mask);
        _xsaves64(p, mask);
        _xrstors(p, mask);
        _xrstors64(p, mask);
        _xsetbv(index, mask);
    }
}
