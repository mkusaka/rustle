#![feature(stdarch_aarch64_sve)]
use core::arch::aarch64::*;
use std::hint::black_box;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

macro_rules! query {
    ($name:ident,$true:ident,$lt:ident,$count:ident) => {
        #[inline(never)]
        #[target_feature(enable = "sve")]
        unsafe fn $name(n: u64) -> u64 {
            $count($true(), $lt(0, n))
        }
    };
}
query!(bytes, svptrue_b8, svwhilelt_b8_u64, svcntp_b8);
query!(halves, svptrue_b16, svwhilelt_b16_u64, svcntp_b16);
query!(words, svptrue_b32, svwhilelt_b32_u64, svcntp_b32);
query!(doubles, svptrue_b64, svwhilelt_b64_u64, svcntp_b64);

fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        let actual = unsafe { prctl(50, vl, 0usize, 0usize, 0usize) };
        assert_eq!(actual, vl as i32);
        for n in 0u64..=260 {
            let n = black_box(n);
            unsafe {
                assert_eq!(bytes(n), n.min(vl as u64));
                assert_eq!(halves(n), n.min(vl as u64 / 2));
                assert_eq!(words(n), n.min(vl as u64 / 4));
                assert_eq!(doubles(n), n.min(vl as u64 / 8));
            }
            checks += 4;
        }
    }
    println!("{checks} stdarch SVE lane counts passed");
}
