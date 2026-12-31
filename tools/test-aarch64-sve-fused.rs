#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! integer {
    ($run:ident,$ty:ty,$lt:ident,$load:ident,$store:ident,
     $mla:ident,$mls:ident,$mad:ident,$msb:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let a: [$ty; 256] =
                std::array::from_fn(|i| (i as u64).wrapping_mul(0x8f21_b947_7331_11c3) as $ty);
            let b: [$ty; 256] = std::array::from_fn(|i| (i * 37 + 1) as $ty);
            let c: [$ty; 256] = std::array::from_fn(|i| {
                (i as u64)
                    .wrapping_add(3)
                    .wrapping_mul(0xb820_d194_ab85_61b1) as $ty
            });
            let all = $lt(0, 256);
            let x = unsafe { $load(all, a.as_ptr()) };
            let y = unsafe { $load(all, b.as_ptr()) };
            let z = unsafe { $load(all, c.as_ptr()) };
            for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                let pg = $lt(0, k as u64);
                for op in 0..4 {
                    let mut out = [0 as $ty; 256];
                    let r = match op {
                        0 => $mla(pg, x, y, z),
                        1 => $mls(pg, x, y, z),
                        2 => $mad(pg, x, y, z),
                        _ => $msb(pg, x, y, z),
                    };
                    unsafe { $store(all, out.as_mut_ptr(), r) }
                    for i in 0..lanes {
                        let (a, b, c) = (a[i], b[i], c[i]);
                        let expected = match op {
                            _ if i >= k => a,
                            0 => a.wrapping_add(b.wrapping_mul(c)),
                            1 => a.wrapping_sub(b.wrapping_mul(c)),
                            2 => c.wrapping_add(a.wrapping_mul(b)),
                            _ => c.wrapping_sub(a.wrapping_mul(b)),
                        };
                        assert_eq!(
                            out[i],
                            expected,
                            "{} op={op} vl={vl} k={k} i={i}",
                            stringify!($ty)
                        );
                    }
                }
            }
            20
        }
    };
}

macro_rules! float {
    ($run:ident,$ty:ty,$lt:ident,$load:ident,$store:ident,
     $mla:ident,$mls:ident,$mad:ident,$msb:ident,$nmla:ident,$nmls:ident,$nmad:ident,$nmsb:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let e = <$ty>::EPSILON;
            let cases = [
                (-1.0, 1.0 + e, 1.0 - e),
                (1.0 + e, 1.0 - e, -1.0),
                (7.25, -3.5, 2.25),
                (-0.0, 0.0, -0.0),
                (0.0, -0.0, 0.0),
                (<$ty>::INFINITY, 0.0, 3.0),
                (1.0, <$ty>::NAN, -2.0),
                (<$ty>::MAX, 0.5, <$ty>::MIN_POSITIVE),
            ];
            let mut checks = 0;
            for offset in 0..cases.len() {
                let a: [$ty; 64] = std::array::from_fn(|i| cases[(offset + i) % cases.len()].0);
                let b: [$ty; 64] = std::array::from_fn(|i| cases[(offset + i) % cases.len()].1);
                let c: [$ty; 64] = std::array::from_fn(|i| cases[(offset + i) % cases.len()].2);
                let all = $lt(0, 256);
                let x = unsafe { $load(all, a.as_ptr()) };
                let y = unsafe { $load(all, b.as_ptr()) };
                let z = unsafe { $load(all, c.as_ptr()) };
                for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                    let pg = $lt(0, k as u64);
                    for op in 0..8 {
                        let mut out = [0.0 as $ty; 64];
                        let r = match op {
                            0 => $mla(pg, x, y, z),
                            1 => $mls(pg, x, y, z),
                            2 => $mad(pg, x, y, z),
                            3 => $msb(pg, x, y, z),
                            4 => $nmla(pg, x, y, z),
                            5 => $nmls(pg, x, y, z),
                            6 => $nmad(pg, x, y, z),
                            _ => $nmsb(pg, x, y, z),
                        };
                        unsafe { $store(all, out.as_mut_ptr(), r) }
                        for i in 0..lanes {
                            let (a, b, c) = (a[i], b[i], c[i]);
                            let expected = match op {
                                _ if i >= k => a,
                                0 => b.mul_add(c, a),
                                1 => (-b).mul_add(c, a),
                                2 => a.mul_add(b, c),
                                3 => (-a).mul_add(b, c),
                                4 => (-b).mul_add(c, -a),
                                5 => b.mul_add(c, -a),
                                6 => (-a).mul_add(b, -c),
                                _ => a.mul_add(b, -c),
                            };
                            if expected.is_nan() {
                                assert!(out[i].is_nan());
                            } else {
                                assert_eq!(
                                    out[i].to_bits(),
                                    expected.to_bits(),
                                    "{} op={op} vl={vl} k={k} i={i} a={a} b={b} c={c}",
                                    stringify!($ty)
                                );
                            }
                        }
                        checks += 1;
                    }
                }
            }
            checks
        }
    };
}
integer!(
    run8,
    i8,
    svwhilelt_b8_u64,
    svld1_s8,
    svst1_s8,
    svmla_s8_m,
    svmls_s8_m,
    svmad_s8_m,
    svmsb_s8_m
);
integer!(
    run16,
    i16,
    svwhilelt_b16_u64,
    svld1_s16,
    svst1_s16,
    svmla_s16_m,
    svmls_s16_m,
    svmad_s16_m,
    svmsb_s16_m
);
integer!(
    run32,
    i32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svmla_s32_m,
    svmls_s32_m,
    svmad_s32_m,
    svmsb_s32_m
);
float!(
    float32,
    f32,
    svwhilelt_b32_u64,
    svld1_f32,
    svst1_f32,
    svmla_f32_m,
    svmls_f32_m,
    svmad_f32_m,
    svmsb_f32_m,
    svnmla_f32_m,
    svnmls_f32_m,
    svnmad_f32_m,
    svnmsb_f32_m
);
integer!(
    run64,
    i64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svmla_s64_m,
    svmls_s64_m,
    svmad_s64_m,
    svmsb_s64_m
);
float!(
    float64,
    f64,
    svwhilelt_b64_u64,
    svld1_f64,
    svst1_f64,
    svmla_f64_m,
    svmls_f64_m,
    svmad_f64_m,
    svmsb_f64_m,
    svnmla_f64_m,
    svnmls_f64_m,
    svnmad_f64_m,
    svnmsb_f64_m
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks +=
            unsafe { run8(vl) + run16(vl) + run32(vl) + run64(vl) + float32(vl) + float64(vl) };
    }
    println!("{checks} SVE multiply-accumulate operations passed");
}
