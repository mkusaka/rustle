#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;
use std::hint::black_box;

// The scalar interface lets us check FFR without a scalable-vector ABI.
// p0 and p1 are caller-saved. These probes require a CPU supporting SVE.
core::arch::global_asm!(r#"
    .text
    .p2align 2
    .global clear_ffr
    .type clear_ffr,%function
clear_ffr:
    .inst 0xd503245f // bti c
    .inst 0x2518e400 // pfalse p0.b
    .inst 0x25289000 // wrffr p0.b
    ret
    .size clear_ffr, .-clear_ffr
    .global count_ffr
    .type count_ffr,%function
count_ffr:
    .inst 0xd503245f // bti c
    .inst 0x2519f000 // rdffr p0.b
    .inst 0x2518e3e1 // ptrue p1.b
    .inst 0x25208400 // cntp x0, p1, p0.b
    ret
    .size count_ffr, .-count_ffr
"#);

unsafe extern "C" {
    fn clear_ffr();
    fn count_ffr() -> u64;
    fn prctl(option: i32, ...) -> i32;
}

// The vector length is thread state. Run a fresh, non-inlined call
// after each change and pass only scalars over the function boundary.
#[inline(never)]
#[target_feature(enable = "sve")]
unsafe fn verify(bytes: u64) -> usize {
    unsafe {
        clear_ffr();
        assert_eq!(count_ffr(), 0);
        svsetffr();
        assert_eq!(count_ffr(), bytes);
    }
    let mut checks = 2;
    macro_rules! counts {
        ($width:literal, $plain:ident, $pat:ident) => {{
            let n = bytes / $width;
            assert_eq!($plain(), n);
            assert_eq!($pat::<{svpattern::SV_ALL}>(), n);
            assert_eq!($pat::<{svpattern::SV_POW2}>(), 1 << n.ilog2());
            assert_eq!($pat::<{svpattern::SV_MUL3}>(), n / 3 * 3);
            assert_eq!($pat::<{svpattern::SV_MUL4}>(), n / 4 * 4);
            let fixed = [
                $pat::<{svpattern::SV_VL1}>(), $pat::<{svpattern::SV_VL2}>(),
                $pat::<{svpattern::SV_VL3}>(), $pat::<{svpattern::SV_VL4}>(),
                $pat::<{svpattern::SV_VL5}>(), $pat::<{svpattern::SV_VL6}>(),
                $pat::<{svpattern::SV_VL7}>(), $pat::<{svpattern::SV_VL8}>(),
                $pat::<{svpattern::SV_VL16}>(), $pat::<{svpattern::SV_VL32}>(),
                $pat::<{svpattern::SV_VL64}>(), $pat::<{svpattern::SV_VL128}>(),
                $pat::<{svpattern::SV_VL256}>(),
            ];
            for (actual, want) in fixed.into_iter().zip([1,2,3,4,5,6,7,8,16,32,64,128,256]) {
                assert_eq!(actual, if n >= want { want } else { 0 });
            }
            checks += 18;
        }};
    }
    counts!(1, svcntb, svcntb_pat);
    counts!(2, svcnth, svcnth_pat);
    counts!(4, svcntw, svcntw_pat);
    counts!(8, svcntd, svcntd_pat);

    macro_rules! saturation {
        ($width:literal, $ty:ty, $inc:ident, $dec:ident, $pinc:ident, $pdec:ident) => {{
            let n = (bytes / $width) as $ty;
            for value in [<$ty>::MIN, <$ty>::MIN + 1, 0, 1, <$ty>::MAX - 1, <$ty>::MAX] {
                let value = black_box(value);
                assert_eq!($inc::<1>(value), value.saturating_add(n));
                assert_eq!($dec::<16>(value), value.saturating_sub(n * 16));
                assert_eq!($pinc::<{svpattern::SV_MUL3}, 7>(value), value.saturating_add(n / 3 * 3 * 7));
                assert_eq!($pdec::<{svpattern::SV_VL8}, 11>(value), value.saturating_sub(if n >= 8 { 88 } else { 0 }));
                checks += 4;
            }
        }};
    }
    saturation!(1, i32, svqincb_n_s32, svqdecb_n_s32, svqincb_pat_n_s32, svqdecb_pat_n_s32);
    saturation!(1, i64, svqincb_n_s64, svqdecb_n_s64, svqincb_pat_n_s64, svqdecb_pat_n_s64);
    saturation!(1, u32, svqincb_n_u32, svqdecb_n_u32, svqincb_pat_n_u32, svqdecb_pat_n_u32);
    saturation!(1, u64, svqincb_n_u64, svqdecb_n_u64, svqincb_pat_n_u64, svqdecb_pat_n_u64);
    saturation!(2, i32, svqinch_n_s32, svqdech_n_s32, svqinch_pat_n_s32, svqdech_pat_n_s32);
    saturation!(2, i64, svqinch_n_s64, svqdech_n_s64, svqinch_pat_n_s64, svqdech_pat_n_s64);
    saturation!(2, u32, svqinch_n_u32, svqdech_n_u32, svqinch_pat_n_u32, svqdech_pat_n_u32);
    saturation!(2, u64, svqinch_n_u64, svqdech_n_u64, svqinch_pat_n_u64, svqdech_pat_n_u64);
    saturation!(4, i32, svqincw_n_s32, svqdecw_n_s32, svqincw_pat_n_s32, svqdecw_pat_n_s32);
    saturation!(4, i64, svqincw_n_s64, svqdecw_n_s64, svqincw_pat_n_s64, svqdecw_pat_n_s64);
    saturation!(4, u32, svqincw_n_u32, svqdecw_n_u32, svqincw_pat_n_u32, svqdecw_pat_n_u32);
    saturation!(4, u64, svqincw_n_u64, svqdecw_n_u64, svqincw_pat_n_u64, svqdecw_pat_n_u64);
    saturation!(8, i32, svqincd_n_s32, svqdecd_n_s32, svqincd_pat_n_s32, svqdecd_pat_n_s32);
    saturation!(8, i64, svqincd_n_s64, svqdecd_n_s64, svqincd_pat_n_s64, svqdecd_pat_n_s64);
    saturation!(8, u32, svqincd_n_u32, svqdecd_n_u32, svqincd_pat_n_u32, svqdecd_pat_n_u32);
    saturation!(8, u64, svqincd_n_u64, svqdecd_n_u64, svqincd_pat_n_u64, svqdecd_pat_n_u64);
    checks
}

fn main() {
    const PR_SVE_SET_VL: i32 = 50;
    let mut checks = 0;
    for bytes in [16usize, 32, 48, 64, 128, 256] {
        let actual = unsafe { prctl(PR_SVE_SET_VL, bytes, 0usize, 0usize, 0usize) };
        assert_eq!(actual, bytes as i32);
        checks += unsafe { verify(black_box(bytes as u64)) };
    }
    println!("{checks} scalar SVE checks at six vector lengths passed");
}
