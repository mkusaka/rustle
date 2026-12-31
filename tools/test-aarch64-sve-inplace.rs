#![feature(link_llvm_intrinsics, stdarch_aarch64_sve, core_intrinsics)]
#![allow(internal_features, improper_ctypes)]
use core::arch::aarch64::{svbool_t as Pred, svint8_t as Bytes};
use core::intrinsics::simd::simd_select;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.aarch64.sve.whilelo.nxv16i1.i64"]
    fn prefix(i: u64, end: u64) -> Pred;
    #[link_name = "llvm.aarch64.sve.cntp.nxv16i1"]
    fn count(pg: Pred, x: Pred) -> u64;
    #[link_name = "llvm.aarch64.sve.ld1.nxv16i8"]
    fn load(pg: Pred, ptr: *const i8) -> Bytes;
    #[link_name = "llvm.aarch64.sve.st1.nxv16i8"]
    fn store(x: Bytes, pg: Pred, ptr: *mut i8);
    #[link_name = "llvm.aarch64.sve.dup.x.nxv16i8"]
    fn dup(x: i8) -> Bytes;
    #[link_name = "llvm.aarch64.sve.add.nxv16i8"]
    fn add(pg: Pred, x: Bytes, y: Bytes) -> Bytes;
    #[link_name = "llvm.aarch64.sve.mul.nxv16i8"]
    fn mul(pg: Pred, x: Bytes, y: Bytes) -> Bytes;
    #[link_name = "llvm.aarch64.sve.sub.nxv16i8"]
    fn sub(pg: Pred, x: Bytes, y: Bytes) -> Bytes;
}

#[inline(never)]
#[target_feature(enable = "sve")]
unsafe fn update(data: &mut [i8], limit: usize, factor: i8) {
    let mut i = 0;
    while i < data.len() {
        unsafe {
            let pg = prefix(i as u64, data.len() as u64);
            let mask = prefix(i as u64, limit as u64);
            let ptr = data.as_mut_ptr().add(i);
            let input = load(pg, ptr);
            let product = mul(pg, input, dup(factor));
            let a = add(pg, product, input);
            let b = sub(pg, product, input);
            store(simd_select(mask, a, b), pg, ptr);
            i += count(pg, pg) as usize;
        }
    }
}

fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        for n in [0, 1, vl - 1, vl, vl + 1, vl * 2, vl * 3 + 7] {
            for limit in [0, n / 2, n.saturating_sub(1), n] {
                for factor in [-128i8, -1, 0, 9, 127] {
                    let mut actual: Vec<i8> = (0..n + 2).map(|i| (i * 169 + 37) as i8).collect();
                    let mut expected = actual.clone();
                    for (i, x) in expected[1..n + 1].iter_mut().enumerate() {
                        let adjust = if i < limit { *x } else { x.wrapping_neg() };
                        *x = x.wrapping_mul(factor).wrapping_add(adjust);
                    }
                    unsafe { update(&mut actual[1..n + 1], limit, factor) }
                    assert_eq!(
                        actual, expected,
                        "vl={vl} n={n} limit={limit} factor={factor}"
                    );
                    checks += 1;
                }
            }
        }
    }
    println!("{checks} SVE in-place updates passed");
}
