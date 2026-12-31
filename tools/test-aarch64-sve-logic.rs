#![feature(link_llvm_intrinsics, stdarch_aarch64_sve)]
#![allow(internal_features, improper_ctypes)]
use core::arch::aarch64::svbool_t as Pred;
use std::hint::black_box;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.aarch64.sve.ptrue.nxv16i1"]
    fn ptrue(pattern: i32) -> Pred;
    #[link_name = "llvm.aarch64.sve.cntp.nxv16i1"]
    fn count(pg: Pred, bits: Pred) -> u64;
    #[link_name = "llvm.aarch64.sve.whilelo.nxv16i1.i64"]
    fn prefix(start: u64, end: u64) -> Pred;
    #[link_name = "llvm.aarch64.sve.and.z.nxv16i1"]
    fn p_and(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.bic.z.nxv16i1"]
    fn p_bic(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.eor.z.nxv16i1"]
    fn p_eor(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.nand.z.nxv16i1"]
    fn p_nand(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.nor.z.nxv16i1"]
    fn p_nor(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.orn.z.nxv16i1"]
    fn p_orn(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.orr.z.nxv16i1"]
    fn p_orr(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.ptest.first.nxv16i1"]
    fn test_first(pg: Pred, a: Pred) -> bool;
    #[link_name = "llvm.aarch64.sve.ptest.last.nxv16i1"]
    fn test_last(pg: Pred, a: Pred) -> bool;
    #[link_name = "llvm.aarch64.sve.ptest.any.nxv16i1"]
    fn test_any(pg: Pred, a: Pred) -> bool;
    #[link_name = "llvm.aarch64.sve.zip1.nxv16i1"]
    fn zip1(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.zip2.nxv16i1"]
    fn zip2(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.uzp1.nxv16i1"]
    fn uzp1(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.uzp2.nxv16i1"]
    fn uzp2(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.trn1.nxv16i1"]
    fn trn1(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.trn2.nxv16i1"]
    fn trn2(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.pfirst.nxv16i1"]
    fn pfirst(a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.pnext.nxv16i1"]
    fn pnext(a: Pred, b: Pred) -> Pred;
}

#[inline(never)]
#[target_feature(enable = "sve")]
unsafe fn verify(vl: u64) -> usize {
    let mut checks = 0;
    unsafe {
        let all = ptrue(31);
        let empty = prefix(0, 0);
        for n in [
            0, 1, 2, 7, 15, 16, 17, 31, 33, 63, 64, 127, 128, 129, 191, 255, 256,
        ] {
            let n = black_box(n).min(vl);
            let m = vl - n;
            let a = prefix(0, n);
            let b = prefix(0, m);
            for k in [0, 1, vl / 2, vl - 1, vl] {
                let pg = prefix(0, k);
                let x = n.min(k);
                let y = m.min(k);
                let both = x.min(y);
                let either = x.max(y);
                assert_eq!(count(all, p_and(pg, a, b)), both);
                assert_eq!(count(all, p_bic(pg, a, b)), x - both);
                assert_eq!(count(all, p_eor(pg, a, b)), either - both);
                assert_eq!(count(all, p_nand(pg, a, b)), k - both);
                assert_eq!(count(all, p_nor(pg, a, b)), k - either);
                assert_eq!(count(all, p_orn(pg, a, b)), k - y + both);
                assert_eq!(count(all, p_orr(pg, a, b)), either);
                assert_eq!(test_first(pg, a), x > 0);
                assert_eq!(test_any(pg, a), x > 0);
                assert_eq!(test_last(pg, a), k != 0 && n >= k);
                let f = pfirst(pg, empty);
                assert_eq!(count(all, f), u64::from(k > 0));
                assert_eq!(count(all, pnext(pg, f)), u64::from(k > 1));
                checks += 12;

                // Compare the active prefix after each permutation. Test
                // both halves and odd positions, including non-power-of-two VL.
                let mut want = [0u64; 6];
                for i in 0..k {
                    let source = if i % 2 == 0 { n } else { m };
                    want[0] += u64::from(i / 2 < source);
                    want[1] += u64::from((i + vl) / 2 < source);
                    let half = if i < vl / 2 { n } else { m };
                    want[2] += u64::from((i * 2) % vl < half);
                    want[3] += u64::from((i * 2) % vl + 1 < half);
                    want[4] += u64::from((i & !1) < source);
                    want[5] += u64::from((i | 1) < source);
                }
                let actual = [
                    count(pg, zip1(a, b)),
                    count(pg, zip2(a, b)),
                    count(pg, uzp1(a, b)),
                    count(pg, uzp2(a, b)),
                    count(pg, trn1(a, b)),
                    count(pg, trn2(a, b)),
                ];
                assert_eq!(actual, want);
                checks += 6;
            }
        }
    }
    checks
}

fn main() {
    let mut checks = 0;
    for vl in [16usize, 32, 48, 64, 128, 256] {
        assert_eq!(unsafe { prctl(50, vl, 0usize, 0usize, 0usize) }, vl as i32);
        checks += unsafe { verify(black_box(vl as u64)) };
    }
    println!("{checks} predicate logic and permutation checks passed");
}
