#![feature(link_llvm_intrinsics, stdarch_aarch64_sve, core_intrinsics)]
#![allow(internal_features, improper_ctypes)]
use core::arch::aarch64::svbool_t as Pred;
use core::intrinsics::simd::simd_select;
use std::hint::black_box;
unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.aarch64.sve.dup.x.nxv16i1"]
    fn dup(flag: bool) -> Pred;
    #[link_name = "llvm.aarch64.sve.cntp.nxv16i1"]
    fn count(pg: Pred, bits: Pred) -> u64;
    #[link_name = "llvm.aarch64.sve.whilelo.nxv16i1.i64"]
    fn prefix(start: u64, end: u64) -> Pred;
    #[link_name = "llvm.aarch64.sve.eor.z.nxv16i1"]
    fn xor(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brka.nxv16i1"]
    fn after_m(inactive: Pred, pg: Pred, x: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brkb.nxv16i1"]
    fn before_m(inactive: Pred, pg: Pred, x: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brka.z.nxv16i1"]
    fn after(pg: Pred, x: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brkb.z.nxv16i1"]
    fn before(pg: Pred, x: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brkn.z.nxv16i1"]
    fn next(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brkpa.z.nxv16i1"]
    fn prop_after(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.brkpb.z.nxv16i1"]
    fn prop_before(pg: Pred, a: Pred, b: Pred) -> Pred;
    #[link_name = "llvm.aarch64.sve.sqincp.n32.nxv16i1"]
    fn inc_i32(x: i32, pg: Pred) -> i32;
    #[link_name = "llvm.aarch64.sve.sqdecp.n32.nxv16i1"]
    fn dec_i32(x: i32, pg: Pred) -> i32;
    #[link_name = "llvm.aarch64.sve.uqincp.n32.nxv16i1"]
    fn inc_u32(x: u32, pg: Pred) -> u32;
    #[link_name = "llvm.aarch64.sve.uqdecp.n32.nxv16i1"]
    fn dec_u32(x: u32, pg: Pred) -> u32;
    #[link_name = "llvm.aarch64.sve.sqincp.n64.nxv16i1"]
    fn inc_i64(x: i64, pg: Pred) -> i64;
    #[link_name = "llvm.aarch64.sve.sqdecp.n64.nxv16i1"]
    fn dec_i64(x: i64, pg: Pred) -> i64;
    #[link_name = "llvm.aarch64.sve.uqincp.n64.nxv16i1"]
    fn inc_u64(x: u64, pg: Pred) -> u64;
    #[link_name = "llvm.aarch64.sve.uqdecp.n64.nxv16i1"]
    fn dec_u64(x: u64, pg: Pred) -> u64;

}

#[inline(never)]
#[target_feature(enable = "sve")]
unsafe fn verify(vl: u64) -> usize {
    let mut checks = 0;
    unsafe {
        let all = dup(black_box(true));
        let empty = dup(black_box(false));
        assert_eq!(count(all, all), vl);
        assert_eq!(count(all, empty), 0);
        checks += 2;
        for n in [
            0, 1, 2, 7, 15, 16, 17, 31, 33, 63, 64, 127, 128, 129, 191, 255, 256,
        ] {
            let n = black_box(n).min(vl);
            let first = prefix(0, n);
            let rest = xor(all, first, all);
            let chosen: Pred = simd_select(first, all, empty);
            assert_eq!(count(all, chosen), n);
            assert_eq!(count(all, next(all, all, first)), n);
            assert_eq!(count(all, next(all, empty, first)), 0);
            checks += 3;
            for k in [0, 1, vl / 2, vl - 1, vl] {
                let pg = prefix(0, k);
                let inc = (n + 1).min(k);
                let exc = n.min(k);
                assert_eq!(count(all, after(pg, rest)), inc);
                assert_eq!(count(all, before(pg, rest)), exc);
                assert_eq!(count(all, after_m(all, pg, rest)), inc + vl - k);
                assert_eq!(count(all, before_m(all, pg, rest)), exc + vl - k);
                assert_eq!(count(all, prop_after(pg, all, rest)), inc);
                assert_eq!(count(all, prop_before(pg, all, rest)), exc);
                assert_eq!(count(all, prop_before(pg, empty, rest)), 0);
                checks += 7;
            }
            macro_rules! scalar {
                ($ty:ty,$inc:ident,$dec:ident) => {
                    for v in [<$ty>::MIN, <$ty>::MIN + 1, 0, 1, <$ty>::MAX - 1, <$ty>::MAX] {
                        let v = black_box(v);
                        assert_eq!($inc(v, first), v.saturating_add(n as $ty));
                        assert_eq!($dec(v, first), v.saturating_sub(n as $ty));
                        checks += 2;
                    }
                };
            }
            scalar!(i32, inc_i32, dec_i32);
            scalar!(u32, inc_u32, dec_u32);
            scalar!(i64, inc_i64, dec_i64);
            scalar!(u64, inc_u64, dec_u64);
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
    println!("{checks} predicate arithmetic and break checks passed");
}
