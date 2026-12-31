#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! test {
    ($run:ident,$vector:ident,$size:literal,$lt:ident,$dup:ident,$count:ident,
     $inc32:ident,$dec32:ident,$incu32:ident,$decu32:ident,$inc64:ident,$dec64:ident,$incu64:ident,$decu64:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $vector(n: u64, base: u64) -> [u64; 9] {
            let pg = $lt(0, n);
            [
                $count($dup(true), pg),
                $inc32(base as i32, pg) as u64,
                $dec32(base as i32, pg) as u64,
                $incu32(base as u32, pg) as u64,
                $decu32(base as u32, pg) as u64,
                $inc64(base as i64, pg) as u64,
                $dec64(base as i64, pg) as u64,
                $incu64(base, pg),
                $decu64(base, pg),
            ]
        }

        fn $run(vl: usize) -> usize {
            let mut checks = 0;
            let lanes = (vl / $size) as u64;
            for n in [0, 1, lanes / 2, lanes - 1, lanes, lanes + 1] {
                let k = n.min(lanes);
                for base in [
                    0,
                    3,
                    i32::MIN as u64 + 1,
                    i32::MAX as u64 - 1,
                    u32::MAX as u64 - 1,
                    i64::MIN as u64 + 1,
                    i64::MAX as u64 - 1,
                    u64::MAX - 1,
                ] {
                    let got = unsafe { $vector(n, base) };
                    let expected = [
                        k,
                        (base as i32).saturating_add(k as i32) as u64,
                        (base as i32).saturating_sub(k as i32) as u64,
                        (base as u32).saturating_add(k as u32) as u64,
                        (base as u32).saturating_sub(k as u32) as u64,
                        (base as i64).saturating_add(k as i64) as u64,
                        (base as i64).saturating_sub(k as i64) as u64,
                        base.saturating_add(k),
                        base.saturating_sub(k),
                    ];
                    assert_eq!(got, expected, "vl={vl} lanes={lanes} n={n} base={base}");
                    checks += got.len();
                }
            }
            checks
        }
    };
}
test!(
    run8,
    vector8,
    1,
    svwhilelt_b8_u64,
    svdup_n_b8,
    svcntp_b8,
    svqincp_n_s32_b8,
    svqdecp_n_s32_b8,
    svqincp_n_u32_b8,
    svqdecp_n_u32_b8,
    svqincp_n_s64_b8,
    svqdecp_n_s64_b8,
    svqincp_n_u64_b8,
    svqdecp_n_u64_b8
);
test!(
    run16,
    vector16,
    2,
    svwhilelt_b16_u64,
    svdup_n_b16,
    svcntp_b16,
    svqincp_n_s32_b16,
    svqdecp_n_s32_b16,
    svqincp_n_u32_b16,
    svqdecp_n_u32_b16,
    svqincp_n_s64_b16,
    svqdecp_n_s64_b16,
    svqincp_n_u64_b16,
    svqdecp_n_u64_b16
);
test!(
    run32,
    vector32,
    4,
    svwhilelt_b32_u64,
    svdup_n_b32,
    svcntp_b32,
    svqincp_n_s32_b32,
    svqdecp_n_s32_b32,
    svqincp_n_u32_b32,
    svqdecp_n_u32_b32,
    svqincp_n_s64_b32,
    svqdecp_n_s64_b32,
    svqincp_n_u64_b32,
    svqdecp_n_u64_b32
);
test!(
    run64,
    vector64,
    8,
    svwhilelt_b64_u64,
    svdup_n_b64,
    svcntp_b64,
    svqincp_n_s32_b64,
    svqdecp_n_s32_b64,
    svqincp_n_u32_b64,
    svqdecp_n_u32_b64,
    svqincp_n_s64_b64,
    svqdecp_n_s64_b64,
    svqincp_n_u64_b64,
    svqdecp_n_u64_b64
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += run8(vl) + run16(vl) + run32(vl) + run64(vl);
    }
    println!("{checks} SVE width checks passed");
}
