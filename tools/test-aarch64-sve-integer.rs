#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! test {
    ($run:ident,$vector:ident,$ty:ty,$ut:ty,$lt:ident,$load:ident,$store:ident,$unsigned:ident,$signed:ident,
     $index:ident,$satadd:ident,$satsub:ident,$uadd:ident,$usub:ident,
     $abs:ident,$neg:ident,$cnt:ident,$clz:ident,$cls:ident,$not:ident,$rbit:ident,$abd:ident,$uabd:ident,$mulh:ident,$umulh:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $vector(a: *const $ty, b: *const $ty, out: *mut $ty, k: u64, op: usize) {
            let all = $lt(0, 256);
            let pg = $lt(0, k);
            let x = unsafe { $load(all, a) };
            let y = unsafe { $load(all, b) };
            let ux = $unsigned(x);
            let uy = $unsigned(y);
            let z = match op {
                0 => $index(85, -73),
                1 => $satadd(x, y),
                2 => $satsub(x, y),
                3 => $signed($uadd(ux, uy)),
                4 => $signed($usub(ux, uy)),
                5 => $abs(x, pg, y),
                6 => $neg(x, pg, y),
                7 => $signed($cnt(ux, pg, y)),
                8 => $signed($clz(ux, pg, y)),
                9 => $signed($cls(ux, pg, y)),
                10 => $not(x, pg, y),
                11 => $rbit(x, pg, y),
                12 => $abd(pg, x, y),
                13 => $signed($uabd(pg, ux, uy)),
                14 => $mulh(pg, x, y),
                _ => $signed($umulh(pg, ux, uy)),
            };
            unsafe { $store(all, out, z) }
        }

        fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let mut checks = 0;
            let mut a: [$ty; 256] =
                std::array::from_fn(|i| (i as u64).wrapping_mul(0x9341_c278_d5a6_93c5) as $ty);
            let mut b: [$ty; 256] =
                std::array::from_fn(|i| (i as u64).wrapping_mul(0x48ac_42c1_08e1_1ff1) as $ty);
            a[..6].copy_from_slice(&[<$ty>::MAX, <$ty>::MIN, 1, 0, -1, <$ty>::MIN]);
            b[..6].copy_from_slice(&[-1, <$ty>::MIN, <$ty>::MAX, 0, -1, 1]);
            for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                for op in 0..16 {
                    let mut out = [37 as $ty; 257];
                    unsafe { $vector(a.as_ptr(), b.as_ptr(), out.as_mut_ptr(), k as u64, op) }
                    assert_eq!(out[lanes], 37);
                    for i in 0..lanes {
                        let (x, y) = (a[i], b[i]);
                        let (ux, uy) = (x as $ut, y as $ut);
                        let expected = match op {
                            0 => (85i32 - 73 * i as i32) as $ty,
                            1 => x.saturating_add(y),
                            2 => x.saturating_sub(y),
                            3 => ux.saturating_add(uy) as $ty,
                            4 => ux.saturating_sub(uy) as $ty,
                            _ if i >= k => x,
                            5 => y.wrapping_abs(),
                            6 => y.wrapping_neg(),
                            7 => y.count_ones() as $ty,
                            8 => y.leading_zeros() as $ty,
                            9 => (y.leading_zeros().max(y.leading_ones()) - 1) as $ty,
                            10 => !y,
                            11 => y.reverse_bits(),
                            12 => x.abs_diff(y) as $ty,
                            13 => ux.abs_diff(uy) as $ty,
                            14 => ((x as i128 * y as i128) >> <$ty>::BITS) as $ty,
                            _ => ((ux as u128 * uy as u128) >> <$ty>::BITS) as $ty,
                        };
                        assert_eq!(
                            out[i],
                            expected,
                            "{} vl={vl} k={k} op={op} i={i}",
                            stringify!($ty)
                        );
                    }
                    checks += 1;
                }
            }
            checks
        }
    };
}
test!(
    run8,
    array8,
    i8,
    u8,
    svwhilelt_b8_u64,
    svld1_s8,
    svst1_s8,
    svreinterpret_u8_s8,
    svreinterpret_s8_u8,
    svindex_s8,
    svqadd_s8,
    svqsub_s8,
    svqadd_u8,
    svqsub_u8,
    svabs_s8_m,
    svneg_s8_m,
    svcnt_s8_m,
    svclz_s8_m,
    svcls_s8_m,
    svnot_s8_m,
    svrbit_s8_m,
    svabd_s8_m,
    svabd_u8_m,
    svmulh_s8_m,
    svmulh_u8_m
);
test!(
    run16,
    array16,
    i16,
    u16,
    svwhilelt_b16_u64,
    svld1_s16,
    svst1_s16,
    svreinterpret_u16_s16,
    svreinterpret_s16_u16,
    svindex_s16,
    svqadd_s16,
    svqsub_s16,
    svqadd_u16,
    svqsub_u16,
    svabs_s16_m,
    svneg_s16_m,
    svcnt_s16_m,
    svclz_s16_m,
    svcls_s16_m,
    svnot_s16_m,
    svrbit_s16_m,
    svabd_s16_m,
    svabd_u16_m,
    svmulh_s16_m,
    svmulh_u16_m
);
test!(
    run32,
    array32,
    i32,
    u32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svreinterpret_u32_s32,
    svreinterpret_s32_u32,
    svindex_s32,
    svqadd_s32,
    svqsub_s32,
    svqadd_u32,
    svqsub_u32,
    svabs_s32_m,
    svneg_s32_m,
    svcnt_s32_m,
    svclz_s32_m,
    svcls_s32_m,
    svnot_s32_m,
    svrbit_s32_m,
    svabd_s32_m,
    svabd_u32_m,
    svmulh_s32_m,
    svmulh_u32_m
);
test!(
    run64,
    array64,
    i64,
    u64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svreinterpret_u64_s64,
    svreinterpret_s64_u64,
    svindex_s64,
    svqadd_s64,
    svqsub_s64,
    svqadd_u64,
    svqsub_u64,
    svabs_s64_m,
    svneg_s64_m,
    svcnt_s64_m,
    svclz_s64_m,
    svcls_s64_m,
    svnot_s64_m,
    svrbit_s64_m,
    svabd_s64_m,
    svabd_u64_m,
    svmulh_s64_m,
    svmulh_u64_m
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += run8(vl) + run16(vl) + run32(vl) + run64(vl);
    }
    println!("{checks} SVE integer operations passed");
}
