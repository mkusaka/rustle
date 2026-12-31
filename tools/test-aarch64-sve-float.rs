#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! floats {
    ($run:ident,$vector:ident,$ty:ty,$lt:ident,$load:ident,$store:ident,$dup:ident,$sel:ident,
     $add:ident,$sub:ident,$mul:ident,$div:ident,$min:ident,$max:ident,$minnm:ident,$maxnm:ident,
     $abs:ident,$neg:ident,$sqrt:ident,$eq:ident,$ne:ident,$ge:ident,$gt:ident,$uo:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $vector(
            a: *const $ty,
            b: *const $ty,
            out: *mut $ty,
            k: u64,
            op: usize,
            value: $ty,
        ) {
            let all = $lt(0, 256);
            let pg = $lt(0, k);
            let x = unsafe { $load(all, a) };
            let y = unsafe { $load(all, b) };
            let z = match op {
                0 => $add(pg, x, y),
                1 => $sub(pg, x, y),
                2 => $mul(pg, x, y),
                3 => $div(pg, x, y),
                4 => $min(pg, x, y),
                5 => $max(pg, x, y),
                6 => $minnm(pg, x, y),
                7 => $maxnm(pg, x, y),
                8 => $abs(x, pg, y),
                9 => $neg(x, pg, y),
                10 => $sqrt(x, pg, y),
                11 => $sel($eq(pg, x, y), $dup(value), x),
                12 => $sel($ne(pg, x, y), $dup(value), x),
                13 => $sel($ge(pg, x, y), $dup(value), x),
                14 => $sel($gt(pg, x, y), $dup(value), x),
                15 => $sel($uo(pg, x, y), $dup(value), x),
                _ => $sel(pg, $dup(value), x),
            };
            unsafe { $store(all, out, z) }
        }

        fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let values: [$ty; 14] = [
                2.0,
                2.0,
                -4.0,
                -0.0,
                0.0,
                1.25,
                <$ty>::NAN,
                <$ty>::INFINITY,
                <$ty>::NEG_INFINITY,
                <$ty>::MAX,
                <$ty>::MIN_POSITIVE,
                <$ty>::from_bits(1),
                -0.75,
                9.0,
            ];
            let mut checks = 0;
            for phase in 0..values.len() {
                let a: [$ty; 64] = std::array::from_fn(|i| values[(phase + i) % values.len()]);
                let b: [$ty; 64] = std::array::from_fn(|i| values[(phase + i + 1) % values.len()]);
                for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                    for op in 0..17 {
                        let mut out = [-27.0 as $ty; 65];
                        let value = -3.75;
                        unsafe {
                            $vector(
                                a.as_ptr(),
                                b.as_ptr(),
                                out.as_mut_ptr(),
                                k as u64,
                                op,
                                value,
                            )
                        }
                        assert_eq!(out[lanes], -27.0);
                        for i in 0..lanes {
                            let (x, y) = (a[i], b[i]);
                            let nan = x.is_nan() || y.is_nan();
                            let min = if x == 0.0 && y == 0.0 { -0.0 } else { x.min(y) };
                            let max = if x == 0.0 && y == 0.0 { 0.0 } else { x.max(y) };
                            let expect = if i >= k {
                                x
                            } else {
                                match op {
                                    0 => x + y,
                                    1 => x - y,
                                    2 => x * y,
                                    3 => x / y,
                                    4 | 5 if nan => <$ty>::NAN,
                                    4 | 6 => min,
                                    5 | 7 => max,
                                    8 => y.abs(),
                                    9 => -y,
                                    10 => y.sqrt(),
                                    11 if x == y => value,
                                    12 if x != y => value,
                                    13 if x >= y => value,
                                    14 if x > y => value,
                                    15 if nan => value,
                                    16 => value,
                                    _ => x,
                                }
                            };
                            if expect.is_nan() {
                                assert!(
                                    out[i].is_nan(),
                                    "{} vl={vl} op={op} k={k} i={i} x={x} y={y} got={}",
                                    stringify!($ty),
                                    out[i]
                                );
                            } else {
                                assert_eq!(
                                    out[i].to_bits(),
                                    expect.to_bits(),
                                    "{} vl={vl} op={op} k={k} i={i} x={x} y={y}",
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
floats!(
    run32,
    array32,
    f32,
    svwhilelt_b32_u64,
    svld1_f32,
    svst1_f32,
    svdup_n_f32,
    svsel_f32,
    svadd_f32_m,
    svsub_f32_m,
    svmul_f32_m,
    svdiv_f32_m,
    svmin_f32_m,
    svmax_f32_m,
    svminnm_f32_m,
    svmaxnm_f32_m,
    svabs_f32_m,
    svneg_f32_m,
    svsqrt_f32_m,
    svcmpeq_f32,
    svcmpne_f32,
    svcmpge_f32,
    svcmpgt_f32,
    svcmpuo_f32
);
floats!(
    run64,
    array64,
    f64,
    svwhilelt_b64_u64,
    svld1_f64,
    svst1_f64,
    svdup_n_f64,
    svsel_f64,
    svadd_f64_m,
    svsub_f64_m,
    svmul_f64_m,
    svdiv_f64_m,
    svmin_f64_m,
    svmax_f64_m,
    svminnm_f64_m,
    svmaxnm_f64_m,
    svabs_f64_m,
    svneg_f64_m,
    svsqrt_f64_m,
    svcmpeq_f64,
    svcmpne_f64,
    svcmpge_f64,
    svcmpgt_f64,
    svcmpuo_f64
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += run32(vl) + run64(vl);
    }
    println!("{checks} SVE floating-point operations passed");
}
