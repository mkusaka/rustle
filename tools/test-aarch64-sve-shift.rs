#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! vectors {
    ($run:ident,$ty:ty,$ut:ty,$lt:ident,$load:ident,$store:ident,$unsigned:ident,$signed:ident,
     $lsl:ident,$lsr:ident,$asr:ident,$bic:ident $(,$sdiv:ident,$udiv:ident,$sdivr:ident,$udivr:ident)?) => {
        #[inline(never)]
        #[target_feature(enable="sve")]
        unsafe fn $run(vl: usize) -> usize {
            let lanes = vl/size_of::<$ty>();
            let bits = <$ty>::BITS as $ty;
            let cases = [
                (<$ty>::MIN,-1),(-1,<$ty>::MIN),(-57,0),(0,19),(12,1),
                (-1,bits-1),(-11,bits),(65,bits+1),(<$ty>::MAX,3),(11,-2),
            ];
            let all = $lt(0,256);
            let mut checks=0;
            for offset in 0..cases.len() {
                let a: [$ty;256] = std::array::from_fn(|i|cases[(offset+i)%cases.len()].0);
                let b: [$ty;256] = std::array::from_fn(|i|cases[(offset+i)%cases.len()].1);
                let x = unsafe { $load(all,a.as_ptr()) };
                let y = unsafe { $load(all,b.as_ptr()) };
                let ux=$unsigned(x);
                let uy=$unsigned(y);
                for k in [0,1,lanes/2,lanes-1,lanes] {
                    let pg=$lt(0,k as u64);
                    for op in 0..if bits>=32 {8} else {4} {
                        let mut out=[0 as $ty;256];
                        let r=match op {
                            0=>$lsl(pg,x,uy),
                            1=>$signed($lsr(pg,ux,uy)),
                            2=>$asr(pg,x,uy),
                            3=>$bic(pg,x,y),
                            $(4=>$sdiv(pg,x,y),
                              5=>$signed($udiv(pg,ux,uy)),
                              6=>$sdivr(pg,x,y),
                              7=>$signed($udivr(pg,ux,uy)),)?
                            _=>unreachable!(),
                        };
                        unsafe { $store(all,out.as_mut_ptr(),r) }
                        for i in 0..lanes {
                            let (a,b)=(a[i],b[i]);
                            let shift=(b as $ut).min(bits as $ut) as u32;
                            let (n,d)=if op<6 {(a,b)} else {(b,a)};
                            let expected=match op {
                                _ if i>=k=>a,
                                0=>a.checked_shl(shift).unwrap_or(0),
                                1=>(a as $ut).checked_shr(shift).unwrap_or(0) as $ty,
                                2=>a >> shift.min(<$ty>::BITS-1),
                                3=>a & !b,
                                _ if d==0=>0,
                                4|6=>n.wrapping_div(d),
                                _=>((n as $ut)/(d as $ut)) as $ty,
                            };
                            assert_eq!(out[i],expected,"{} vl={vl} op={op} i={i} a={a} b={b} k={k}",stringify!($ty));
                        }
                        checks+=1;
                    }
                }
            }
            checks
        }
    };
}
vectors!(
    run8,
    i8,
    u8,
    svwhilelt_b8_u64,
    svld1_s8,
    svst1_s8,
    svreinterpret_u8_s8,
    svreinterpret_s8_u8,
    svlsl_s8_m,
    svlsr_u8_m,
    svasr_s8_m,
    svbic_s8_m
);
vectors!(
    run16,
    i16,
    u16,
    svwhilelt_b16_u64,
    svld1_s16,
    svst1_s16,
    svreinterpret_u16_s16,
    svreinterpret_s16_u16,
    svlsl_s16_m,
    svlsr_u16_m,
    svasr_s16_m,
    svbic_s16_m
);
vectors!(
    run32,
    i32,
    u32,
    svwhilelt_b32_u64,
    svld1_s32,
    svst1_s32,
    svreinterpret_u32_s32,
    svreinterpret_s32_u32,
    svlsl_s32_m,
    svlsr_u32_m,
    svasr_s32_m,
    svbic_s32_m,
    svdiv_s32_m,
    svdiv_u32_m,
    svdivr_s32_m,
    svdivr_u32_m
);
vectors!(
    run64,
    i64,
    u64,
    svwhilelt_b64_u64,
    svld1_s64,
    svst1_s64,
    svreinterpret_u64_s64,
    svreinterpret_s64_u64,
    svlsl_s64_m,
    svlsr_u64_m,
    svasr_s64_m,
    svbic_s64_m,
    svdiv_s64_m,
    svdiv_u64_m,
    svdivr_s64_m,
    svdivr_u64_m
);
fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += unsafe { run8(vl) + run16(vl) + run32(vl) + run64(vl) };
    }
    println!("{checks} SVE shift and divide operations passed");
}
