#![feature(link_llvm_intrinsics, stdarch_aarch64_sve)]
#![allow(internal_features, improper_ctypes)]
use core::arch::aarch64::*;
use std::hint::black_box;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
}

unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.aarch64.sve.ptrue.nxv16i1"]
    fn ptrue(pattern: i32) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.cntp.nxv16i1"]
    fn cntp(pg: svbool_t, op: svbool_t) -> u64;
    #[link_name = "llvm.aarch64.sve.whilelo.nxv16i1.i32"]
    fn lo32(a: u32, b: u32) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilels.nxv16i1.i32"]
    fn ls32(a: u32, b: u32) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilelt.nxv16i1.i32"]
    fn lt32(a: i32, b: i32) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilele.nxv16i1.i32"]
    fn le32(a: i32, b: i32) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilelo.nxv16i1.i64"]
    fn lo64(a: u64, b: u64) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilels.nxv16i1.i64"]
    fn ls64(a: u64, b: u64) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilelt.nxv16i1.i64"]
    fn lt64(a: i64, b: i64) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.whilele.nxv16i1.i64"]
    fn le64(a: i64, b: i64) -> svbool_t;
    #[link_name = "llvm.aarch64.sve.wrffr"]
    fn write_mask(m: svbool_t);
    #[link_name = "llvm.aarch64.sve.rdffr.z"]
    fn read_mask(m: svbool_t) -> svbool_t;
}

#[inline(never)]
#[target_feature(enable = "sve")]
unsafe fn verify(bytes: u64) -> usize {
    let mut checks = 0;
    unsafe {
        let all = ptrue(31);
        assert_eq!(cntp(all, all), bytes);
        assert_eq!(cntp(all, ptrue(30)), bytes / 3 * 3);
        assert_eq!(cntp(all, ptrue(7)), 7);
        checks += 3;
        for n in [
            0u64, 1, 2, 7, 15, 16, 17, 31, 32, 33, 63, 64, 100, 127, 128, 129, 191, 192, 224, 255,
            256, 257,
        ] {
            let n = black_box(n);
            let small = n.min(bytes);
            let large = (n + 1).min(bytes);
            let a = lo64(3, n + 3);
            let b = ls64(3, n + 3);
            assert_eq!(cntp(all, a), small);
            assert_eq!(cntp(all, b), large);
            assert_eq!(cntp(a, b), small);
            assert_eq!(cntp(all, lt64(-5, n as i64 - 5)), small);
            assert_eq!(cntp(all, le64(-5, n as i64 - 5)), large);
            assert_eq!(cntp(all, lo32(1, n as u32 + 1)), small);
            assert_eq!(cntp(all, ls32(1, n as u32 + 1)), large);
            assert_eq!(cntp(all, lt32(-3, n as i32 - 3)), small);
            assert_eq!(cntp(all, le32(-3, n as i32 - 3)), large);
            let chosen = if n % 2 == 0 { a } else { b };
            assert_eq!(cntp(all, chosen), if n % 2 == 0 { small } else { large });
            write_mask(a);
            assert_eq!(cntp(all, read_mask(all)), small);
            assert_eq!(cntp(all, read_mask(b)), small);
            checks += 12;
        }
        svsetffr();
    }
    checks
}

fn main() {
    let mut checks = 0;
    for bytes in [16usize, 32, 48, 64, 128, 256] {
        let actual = unsafe { prctl(50, bytes, 0usize, 0usize, 0usize) };
        assert_eq!(actual, bytes as i32);
        checks += unsafe { verify(black_box(bytes as u64)) };
    }
    println!("{checks} local SVE predicate checks passed");
}
