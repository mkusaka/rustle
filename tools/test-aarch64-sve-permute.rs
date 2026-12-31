#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! test {
    ($run:ident,$vector:ident,$ty:ty,$ut:ty,$lt:ident,$load:ident,$store:ident,$unsigned:ident,
     $zip1:ident,$zip2:ident,$uzp1:ident,$uzp2:ident,$trn1:ident,$trn2:ident,
     $tbl:ident,$splice:ident,$ext:ident,$last:literal) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $vector(a: *const $ty, b: *const $ty, out: *mut $ty, k: u64, op: usize) {
            let all = $lt(0, 256);
            let pg = $lt(0, k);
            let x = unsafe { $load(all, a) };
            let y = unsafe { $load(all, b) };
            let z = match op {
                0 => $zip1(x, y),
                1 => $zip2(x, y),
                2 => $uzp1(x, y),
                3 => $uzp2(x, y),
                4 => $trn1(x, y),
                5 => $trn2(x, y),
                6 => $tbl(x, $unsigned(y)),
                7 => $splice(pg, x, y),
                8 => $ext::<1>(x, y),
                _ => $ext::<$last>(x, y),
            };
            unsafe { $store(all, out, z) }
        }

        fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let mut checks = 0;
            let a: [$ty; 256] = std::array::from_fn(|i| (i * 211 + 93) as $ty);
            let b: [$ty; 256] = std::array::from_fn(|i| (i * 19 + 1) as $ty);
            for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                for op in 0..10 {
                    let mut out = [37 as $ty; 257];
                    unsafe { $vector(a.as_ptr(), b.as_ptr(), out.as_mut_ptr(), k as u64, op) }
                    assert_eq!(out[lanes], 37);
                    for i in 0..lanes {
                        let choose = |j| if i % 2 == 0 { a[j] } else { b[j] };
                        let concat = |j| if j < lanes { a[j] } else { b[j - lanes] };
                        let expected = match op {
                            0 | 1 => choose(i / 2 + op * (lanes / 2)),
                            2 | 3 => concat(i * 2 + op - 2),
                            4 | 5 => choose((i & !1) + op - 4),
                            6 => a[..lanes].get(b[i] as $ut as usize).copied().unwrap_or(0),
                            7 => {
                                if i < k {
                                    a[i]
                                } else {
                                    b[i - k]
                                }
                            }
                            8 => concat(i + 1),
                            _ => concat(if $last < lanes { i + $last } else { i }),
                        };
                        assert_eq!(
                            out[i],
                            expected,
                            "{} vl={vl} op={op} k={k} i={i}",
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
    svzip1_s8,
    svzip2_s8,
    svuzp1_s8,
    svuzp2_s8,
    svtrn1_s8,
    svtrn2_s8,
    svtbl_s8,
    svsplice_s8,
    svext_s8,
    255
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
    svzip1_s16,
    svzip2_s16,
    svuzp1_s16,
    svuzp2_s16,
    svtrn1_s16,
    svtrn2_s16,
    svtbl_s16,
    svsplice_s16,
    svext_s16,
    127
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
    svzip1_s32,
    svzip2_s32,
    svuzp1_s32,
    svuzp2_s32,
    svtrn1_s32,
    svtrn2_s32,
    svtbl_s32,
    svsplice_s32,
    svext_s32,
    63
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
    svzip1_s64,
    svzip2_s64,
    svuzp1_s64,
    svuzp2_s64,
    svtrn1_s64,
    svtrn2_s64,
    svtbl_s64,
    svsplice_s64,
    svext_s64,
    31
);

macro_rules! compact {
    ($run:ident,$ty:ty,$lt:ident,$load:ident,$store:ident,$compact:ident,$gt:ident,$dup:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let a: [$ty; 64] = std::array::from_fn(|i| ((i * 23) % 11) as $ty - 5);
            let all = $lt(0, 256);
            let x = unsafe { $load(all, a.as_ptr()) };
            for k in [-7, -3, 0, 3, 7] {
                let mask = $gt(all, x, $dup(k));
                let mut out = [37 as $ty; 64];
                unsafe { $store(all, out.as_mut_ptr(), $compact(mask, x)) }
                let mut expected: Vec<_> = a[..lanes].iter().copied().filter(|&v| v > k).collect();
                expected.resize(lanes, 0);
                assert_eq!(expected, &out[..lanes]);
            }
            5
        }
    };
}
compact!(
    compact32,
    i32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svcompact_s32,
    svcmpgt_s32,
    svdup_n_s32
);
compact!(
    compact64,
    i64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svcompact_s64,
    svcmpgt_s64,
    svdup_n_s64
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += run8(vl) + run16(vl) + run32(vl) + run64(vl);
        checks += unsafe { compact32(vl) + compact64(vl) };
    }
    println!("{checks} SVE integer permutations passed");
}
