//! Compile-only coverage for compiler-allocated tiles. Each input tile
//! supplies the dimensions at runtime, including the reduction width.
#![feature(x86_amx_intrinsics)]
use std::arch::x86_64::*;
use std::hint::black_box;

/// # Safety
/// Requires all tested AMX extensions and compatible, initialized tiles.
/// The output buffer must hold every row at the supplied stride.
#[unsafe(no_mangle)]
pub unsafe fn value_tiles(
    dst: &mut __tile1024i,
    a: &__tile1024i,
    b: &__tile1024i,
    base: *mut u8,
    stride: usize,
    row: u32,
) {
    unsafe {
        __tile_zero(dst);
        __tile_stored(base, stride, *dst);
        __tile_loadd(dst, base, stride);
        black_box(*dst);
        __tile_stream_loadd(dst, base, stride);
        black_box(*dst);
        __tile_loaddrs(dst, base, stride);
        black_box(*dst);
        __tile_stream_loaddrs(dst, base, stride);
        __tile_dpbf16ps(dst, *a, *b);
        __tile_dpbssd(dst, *a, *b);
        __tile_dpbsud(dst, *a, *b);
        __tile_dpbusd(dst, *a, *b);
        __tile_dpbuud(dst, *a, *b);
        __tile_dpfp16ps(dst, *a, *b);
        __tile_cmmimfp16ps(dst, *a, *b);
        __tile_cmmrlfp16ps(dst, *a, *b);
        __tile_dpbf8ps(dst, *a, *b);
        __tile_dpbhf8ps(dst, *a, *b);
        __tile_dphbf8ps(dst, *a, *b);
        __tile_dphf8ps(dst, *a, *b);
        black_box(__tile_cvtrowd2ps(*dst, row));
        black_box(__tile_cvtrowps2phh(*dst, row));
        black_box(__tile_cvtrowps2phl(*dst, row));
        black_box(__tile_cvtrowps2bf16h(*dst, row));
        black_box(__tile_cvtrowps2bf16l(*dst, row));
        black_box(__tile_movrow(*dst, row));
    }
}
