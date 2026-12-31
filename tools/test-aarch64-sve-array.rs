#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

const LEN: usize = 259;
macro_rules! vector_test {
    ($run:ident,$vector:ident,$ty:ty,$ut:ty,$lt:ident,$load:ident,$store:ident,
     $dup:ident,$sel:ident,$add:ident,$sub:ident,$mul:ident,$and:ident,$or:ident,$xor:ident,
     $min:ident,$max:ident,$umin:ident,$umax:ident,$signed:ident,$unsigned:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $vector(a: *const $ty, b: *const $ty, out: *mut $ty, n: u64, k: u64, op: usize) {
            let pg = $lt(0, n);
            let mask = $lt(0, k);
            let x = unsafe { $load(pg, a) };
            let y = unsafe { $load(pg, b) };
            let z = match op {
                0 => $add(mask, x, y),
                1 => $sub(mask, x, y),
                2 => $mul(mask, x, y),
                3 => $and(mask, x, y),
                4 => $or(mask, x, y),
                5 => $xor(mask, x, y),
                6 => $min(mask, x, y),
                7 => $max(mask, x, y),
                8 => $signed($umin(mask, $unsigned(x), $unsigned(y))),
                9 => $signed($umax(mask, $unsigned(x), $unsigned(y))),
                10 => $sel(mask, $dup(-97), x),
                _ => unsafe { $load(mask, a) },
            };
            unsafe { $store(pg, out, z) }
        }

        fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let a: [$ty; LEN] =
                std::array::from_fn(|i| (i as u64).wrapping_mul(0x7341_c278_d5a6_93c5) as $ty);
            let b: [$ty; LEN] = std::array::from_fn(|i| {
                (i as u64)
                    .wrapping_mul(0xb8ac_42c1_08e1_1ff1)
                    .wrapping_add(33) as $ty
            });
            let mut checks = 0;
            for n in [0, 1, lanes - 1, lanes, lanes + 1] {
                for k in [0, 1, n / 2, n.saturating_sub(1), n] {
                    for op in 0..12 {
                        let mut out = [43 as $ty; LEN];
                        unsafe {
                            $vector(
                                a.as_ptr(),
                                b.as_ptr(),
                                out.as_mut_ptr().add(1),
                                n as u64,
                                k as u64,
                                op,
                            )
                        }
                        assert_eq!(out[0], 43);
                        for i in 0..=lanes {
                            let (x, y) = (a[i], b[i]);
                            let expected = if i >= n.min(lanes) {
                                43
                            } else if i >= k {
                                if op == 11 { 0 } else { x }
                            } else {
                                match op {
                                    0 => x.wrapping_add(y),
                                    1 => x.wrapping_sub(y),
                                    2 => x.wrapping_mul(y),
                                    3 => x & y,
                                    4 => x | y,
                                    5 => x ^ y,
                                    6 => x.min(y),
                                    7 => x.max(y),
                                    8 => (x as $ut).min(y as $ut) as $ty,
                                    9 => (x as $ut).max(y as $ut) as $ty,
                                    10 => -97,
                                    _ => x,
                                }
                            };
                            assert_eq!(
                                out[i + 1],
                                expected,
                                "{} vl={vl} n={n} k={k} op={op} i={i}",
                                stringify!($ty)
                            );
                        }
                        checks += 1;
                    }
                }
            }
            checks
        }
    };
}
vector_test!(
    run8,
    array8,
    i8,
    u8,
    svwhilelt_b8_u64,
    svld1_s8,
    svst1_s8,
    svdup_n_s8,
    svsel_s8,
    svadd_s8_m,
    svsub_s8_m,
    svmul_s8_m,
    svand_s8_m,
    svorr_s8_m,
    sveor_s8_m,
    svmin_s8_m,
    svmax_s8_m,
    svmin_u8_m,
    svmax_u8_m,
    svreinterpret_s8_u8,
    svreinterpret_u8_s8
);
vector_test!(
    run16,
    array16,
    i16,
    u16,
    svwhilelt_b16_u64,
    svld1_s16,
    svst1_s16,
    svdup_n_s16,
    svsel_s16,
    svadd_s16_m,
    svsub_s16_m,
    svmul_s16_m,
    svand_s16_m,
    svorr_s16_m,
    sveor_s16_m,
    svmin_s16_m,
    svmax_s16_m,
    svmin_u16_m,
    svmax_u16_m,
    svreinterpret_s16_u16,
    svreinterpret_u16_s16
);
vector_test!(
    run32,
    array32,
    i32,
    u32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svdup_n_s32,
    svsel_s32,
    svadd_s32_m,
    svsub_s32_m,
    svmul_s32_m,
    svand_s32_m,
    svorr_s32_m,
    sveor_s32_m,
    svmin_s32_m,
    svmax_s32_m,
    svmin_u32_m,
    svmax_u32_m,
    svreinterpret_s32_u32,
    svreinterpret_u32_s32
);
vector_test!(
    run64,
    array64,
    i64,
    u64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svdup_n_s64,
    svsel_s64,
    svadd_s64_m,
    svsub_s64_m,
    svmul_s64_m,
    svand_s64_m,
    svorr_s64_m,
    sveor_s64_m,
    svmin_s64_m,
    svmax_s64_m,
    svmin_u64_m,
    svmax_u64_m,
    svreinterpret_s64_u64,
    svreinterpret_u64_s64
);

fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += run8(vl) + run16(vl) + run32(vl) + run64(vl);
    }
    println!("{checks} SVE array operations passed");
}
