#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! reverse {
    ($run:ident,$ty:ty,$lt:ident,$load:ident,$store:ident,$rev:ident,$revb:ident,$sel:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let a: [$ty; 256] = std::array::from_fn(|i| (i * 17 + 31) as $ty);
            let mut out = [0 as $ty; 256];
            let all = $lt(0, 256);
            let x = unsafe { $load(all, a.as_ptr()) };
            let y = $rev(x);
            for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                let mask = $revb($lt(0, k as u64));
                let z = $sel(mask, y, x);
                unsafe { $store(all, out.as_mut_ptr(), z) }
                for i in 0..lanes {
                    let j = if i < lanes - k { i } else { lanes - 1 - i };
                    assert_eq!(
                        out[i],
                        a[j],
                        "{} k={k} i={i} lanes={lanes}",
                        stringify!($ty)
                    );
                }
            }
            5
        }
    };
}

macro_rules! arithmetic {
    ($run:ident,$ty:ty,$ut:ty,$lt:ident,$load:ident,$store:ident,$unsigned:ident,$signed:ident,
     $inc:ident,$dec:ident,$uinc:ident,$udec:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $run(vl: usize) -> usize {
            let lanes = vl / size_of::<$ty>();
            let a: [$ty; 128] = std::array::from_fn(|i| {
                [
                    <$ty>::MIN,
                    <$ty>::MAX,
                    -1,
                    0,
                    -13,
                    9,
                    <$ty>::MAX - 1,
                    <$ty>::MIN + 1,
                ][i % 8]
            });
            let mut out = [0 as $ty; 128];
            let all = $lt(0, 256);
            let x = unsafe { $load(all, a.as_ptr()) };
            let ux = $unsigned(x);
            for k in [0, 1, lanes / 2, lanes - 1, lanes] {
                let mask = $lt(0, k as u64);
                for op in 0..4 {
                    let z = match op {
                        0 => $inc(x, mask),
                        1 => $dec(x, mask),
                        2 => $signed($uinc(ux, mask)),
                        _ => $signed($udec(ux, mask)),
                    };
                    unsafe { $store(all, out.as_mut_ptr(), z) }
                    for i in 0..lanes {
                        let expected = match op {
                            0 => a[i].saturating_add(k as $ty),
                            1 => a[i].saturating_sub(k as $ty),
                            2 => (a[i] as $ut).saturating_add(k as $ut) as $ty,
                            _ => (a[i] as $ut).saturating_sub(k as $ut) as $ty,
                        };
                        assert_eq!(
                            out[i],
                            expected,
                            "{} op={op} k={k} i={i} lanes={lanes}",
                            stringify!($ty)
                        );
                    }
                }
            }
            20
        }
    };
}
reverse!(
    rev8,
    i8,
    svwhilelt_b8_u64,
    svld1_s8,
    svst1_s8,
    svrev_s8,
    svrev_b8,
    svsel_s8
);
reverse!(
    rev16,
    i16,
    svwhilelt_b16_u64,
    svld1_s16,
    svst1_s16,
    svrev_s16,
    svrev_b16,
    svsel_s16
);
arithmetic!(
    arith16,
    i16,
    u16,
    svwhilelt_b16_u64,
    svld1_s16,
    svst1_s16,
    svreinterpret_u16_s16,
    svreinterpret_s16_u16,
    svqincp_s16,
    svqdecp_s16,
    svqincp_u16,
    svqdecp_u16
);
reverse!(
    rev32,
    i32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svrev_s32,
    svrev_b32,
    svsel_s32
);
arithmetic!(
    arith32,
    i32,
    u32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svreinterpret_u32_s32,
    svreinterpret_s32_u32,
    svqincp_s32,
    svqdecp_s32,
    svqincp_u32,
    svqdecp_u32
);
reverse!(
    revf32,
    f32,
    svwhilelt_b32_u64,
    svld1_f32,
    svst1_f32,
    svrev_f32,
    svrev_b32,
    svsel_f32
);
reverse!(
    rev64,
    i64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svrev_s64,
    svrev_b64,
    svsel_s64
);
arithmetic!(
    arith64,
    i64,
    u64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svreinterpret_u64_s64,
    svreinterpret_s64_u64,
    svqincp_s64,
    svqdecp_s64,
    svqincp_u64,
    svqdecp_u64
);
reverse!(
    revf64,
    f64,
    svwhilelt_b64_u64,
    svld1_f64,
    svst1_f64,
    svrev_f64,
    svrev_b64,
    svsel_f64
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += unsafe {
            rev8(vl)
                + rev16(vl)
                + rev32(vl)
                + rev64(vl)
                + revf32(vl)
                + revf64(vl)
                + arith16(vl)
                + arith32(vl)
                + arith64(vl)
        };
    }
    println!("{checks} SVE reverse and count operations passed");
}
