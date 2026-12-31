#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! test {
    ($run:ident,$vector:ident,$ty:ty,$ut:ty,$lt:ident,$load:ident,$unsigned:ident,
     $eq:ident,$ne:ident,$ge:ident,$gt:ident,$hs:ident,$hi:ident,
     $sum:ident,$usum:ident,$max:ident,$min:ident,$umax:ident,$umin:ident,
     $or:ident,$xor:ident,$and:ident,$count:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $vector(a: *const $ty, b: *const $ty, n: u64, op: usize) -> [u64; 10] {
            let pg = $lt(0, n);
            let x = unsafe { $load(pg, a) };
            let y = unsafe { $load(pg, b) };
            let ux = $unsigned(x);
            let uy = $unsigned(y);
            let mask = match op {
                0 => $eq(pg, x, y),
                1 => $ne(pg, x, y),
                2 => $ge(pg, x, y),
                3 => $gt(pg, x, y),
                4 => $hs(pg, ux, uy),
                5 => $hi(pg, ux, uy),
                _ => pg,
            };
            [
                $sum(mask, x) as u64,
                $usum(mask, ux),
                $max(mask, x) as u64,
                $min(mask, x) as u64,
                $umax(mask, ux) as u64,
                $umin(mask, ux) as u64,
                $or(mask, x) as u64,
                $xor(mask, x) as u64,
                $and(mask, x) as u64,
                $count($lt(0, 256), mask),
            ]
        }

        fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let a: [$ty; 256] =
                std::array::from_fn(|i| (i as u64).wrapping_mul(0x9341_c278_d5a6_93c5) as $ty);
            let b: [$ty; 256] = std::array::from_fn(|i| {
                if i % 4 == 0 {
                    a[i]
                } else {
                    (i as u64)
                        .wrapping_mul(0x48ac_42c1_08e1_1ff1)
                        .wrapping_add(33) as $ty
                }
            });
            let mut checks = 0;
            for n in [0, 1, lanes / 2, lanes - 1, lanes, lanes + 1] {
                for op in 0..7 {
                    let got = unsafe { $vector(a.as_ptr(), b.as_ptr(), n as u64, op) };
                    let mut expected = [
                        0,
                        0,
                        <$ty>::MIN as u64,
                        <$ty>::MAX as u64,
                        0,
                        <$ut>::MAX as u64,
                        0,
                        0,
                        u64::MAX,
                        0,
                    ];
                    for i in 0..n.min(lanes) {
                        let (x, y) = (a[i], b[i]);
                        let (ux, uy) = (x as $ut, y as $ut);
                        let active = match op {
                            0 => x == y,
                            1 => x != y,
                            2 => x >= y,
                            3 => x > y,
                            4 => ux >= uy,
                            5 => ux > uy,
                            _ => true,
                        };
                        if active {
                            expected[0] = expected[0].wrapping_add(x as u64);
                            expected[1] = expected[1].wrapping_add(ux as u64);
                            expected[2] = (expected[2] as $ty).max(x) as u64;
                            expected[3] = (expected[3] as $ty).min(x) as u64;
                            expected[4] = expected[4].max(ux as u64);
                            expected[5] = expected[5].min(ux as u64);
                            expected[6] |= x as u64;
                            expected[7] ^= x as u64;
                            expected[8] &= x as u64;
                            expected[9] += 1;
                        }
                    }
                    assert_eq!(got, expected, "{} vl={vl} n={n} op={op}", stringify!($ty));
                    checks += got.len();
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
    svreinterpret_u8_s8,
    svcmpeq_s8,
    svcmpne_s8,
    svcmpge_s8,
    svcmpgt_s8,
    svcmpge_u8,
    svcmpgt_u8,
    svaddv_s8,
    svaddv_u8,
    svmaxv_s8,
    svminv_s8,
    svmaxv_u8,
    svminv_u8,
    svorv_s8,
    sveorv_s8,
    svandv_s8,
    svcntp_b8
);
test!(
    run16,
    array16,
    i16,
    u16,
    svwhilelt_b16_u64,
    svld1_s16,
    svreinterpret_u16_s16,
    svcmpeq_s16,
    svcmpne_s16,
    svcmpge_s16,
    svcmpgt_s16,
    svcmpge_u16,
    svcmpgt_u16,
    svaddv_s16,
    svaddv_u16,
    svmaxv_s16,
    svminv_s16,
    svmaxv_u16,
    svminv_u16,
    svorv_s16,
    sveorv_s16,
    svandv_s16,
    svcntp_b16
);
test!(
    run32,
    array32,
    i32,
    u32,
    svwhilelt_b32_u64,
    svld1_s32,
    svreinterpret_u32_s32,
    svcmpeq_s32,
    svcmpne_s32,
    svcmpge_s32,
    svcmpgt_s32,
    svcmpge_u32,
    svcmpgt_u32,
    svaddv_s32,
    svaddv_u32,
    svmaxv_s32,
    svminv_s32,
    svmaxv_u32,
    svminv_u32,
    svorv_s32,
    sveorv_s32,
    svandv_s32,
    svcntp_b32
);
test!(
    run64,
    array64,
    i64,
    u64,
    svwhilelt_b64_u64,
    svld1_s64,
    svreinterpret_u64_s64,
    svcmpeq_s64,
    svcmpne_s64,
    svcmpge_s64,
    svcmpgt_s64,
    svcmpge_u64,
    svcmpgt_u64,
    svaddv_s64,
    svaddv_u64,
    svmaxv_s64,
    svminv_s64,
    svmaxv_u64,
    svminv_u64,
    svorv_s64,
    sveorv_s64,
    svandv_s64,
    svcntp_b64
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += run8(vl) + run16(vl) + run32(vl) + run64(vl);
    }
    println!("{checks} SVE integer reductions passed");
}
