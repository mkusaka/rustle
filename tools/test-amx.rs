// Compile only. Runtime AMX needs kernel support and per-thread permission.
#![feature(x86_amx_intrinsics)]
use std::arch::x86_64::*;

/// # Safety
/// This compile-only probe must never run. It assumes AMX permission,
/// a valid tile configuration, compatible row indices and accessible
/// storage at every address computed from `p` and `stride`.
#[unsafe(no_mangle)]
pub unsafe fn tiles(p: *mut u8, stride: usize, row: u32) {
    unsafe {
        _tile_loadconfig(p);
        _tile_storeconfig(p);
        _tile_zero::<3>();
        _tile_loadd::<4>(p, stride);
        _tile_stream_loadd::<5>(p, stride);
        _tile_loaddrs::<4>(p, stride);
        _tile_stream_loaddrs::<5>(p, stride);
        _tile_dpbf16ps::<3, 4, 5>();
        _tile_dpbssd::<3, 4, 5>();
        _tile_dpbsud::<3, 4, 5>();
        _tile_dpbusd::<3, 4, 5>();
        _tile_dpbuud::<3, 4, 5>();
        _tile_dpfp16ps::<3, 4, 5>();
        _tile_cmmimfp16ps::<3, 4, 5>();
        _tile_cmmrlfp16ps::<3, 4, 5>();
        _tile_dpbf8ps::<3, 4, 5>();
        _tile_dpbhf8ps::<3, 4, 5>();
        _tile_dphbf8ps::<3, 4, 5>();
        _tile_dphf8ps::<3, 4, 5>();
        macro_rules! rows {
            ($reg:ident, $imm:ident) => {
                std::hint::black_box($reg::<3>(row));
                std::hint::black_box($imm::<3, 5>());
            };
        }
        rows!(_tile_cvtrowd2ps, _tile_cvtrowd2psi);
        rows!(_tile_cvtrowps2phh, _tile_cvtrowps2phhi);
        rows!(_tile_cvtrowps2phl, _tile_cvtrowps2phli);
        rows!(_tile_cvtrowps2bf16h, _tile_cvtrowps2bf16hi);
        rows!(_tile_cvtrowps2bf16l, _tile_cvtrowps2bf16li);
        rows!(_tile_movrow, _tile_movrowi);
        _tile_stored::<3>(p, stride);
        _tile_release();
    }
}
