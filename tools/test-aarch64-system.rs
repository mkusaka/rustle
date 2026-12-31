#![feature(stdarch_aarch64_rand, stdarch_aarch64_mte)]
use core::arch::aarch64::*;
use core::ffi::c_void;
use std::hint::black_box;

unsafe extern "C" {
    fn prctl(option: i32, ...) -> i32;
    fn mmap(addr: *mut c_void, len: usize, prot: i32, flags: i32, fd: i32, offset: i64) -> *mut c_void;
    fn munmap(addr: *mut c_void, len: usize) -> i32;
}

#[target_feature(enable = "rand")]
unsafe fn random() {
    for _ in 0..32 {
        let mut bits = 0xa55au64;
        let status = unsafe { __rndr(black_box(&mut bits)) };
        assert!(matches!(status, 0 | 1));
        if status != 0 {
            assert_eq!(bits, 0);
        }
        let status = unsafe { __rndrrs(black_box(&mut bits)) };
        assert!(matches!(status, 0 | 1));
        if status != 0 {
            assert_eq!(bits, 0);
        }
        black_box(bits);
    }
}

#[target_feature(enable = "mte")]
unsafe fn tags() {
    const PR_SET_TAGGED_ADDR_CTRL: i32 = 55;
    const ENABLE_ALL_TAGS: usize = 1 | (0xffff << 3);
    const PROT_MTE: i32 = 0x20;
    const TAG_MASK: usize = 15 << 56;
    unsafe {
        assert_eq!(prctl(PR_SET_TAGGED_ADDR_CTRL, ENABLE_ALL_TAGS, 0usize, 0usize, 0usize), 0);
        let page = mmap(core::ptr::null_mut(), 4096, 3 | PROT_MTE, 0x22, -1, 0);
        assert_ne!(page as isize, -1);
        let base = page.cast::<u8>();
        for i in 0..16 {
            let p = black_box(base.add(i * 16));
            let tagged = p.map_addr(|a| a | (i << 56));
            let bit = 1u64 << i;
            assert_eq!(__arm_mte_exclude_tag(tagged, 0x4000_0000), 0x4000_0000 | bit);
            assert_eq!(__arm_mte_ptrdiff(tagged, base), (16 * i) as i64);
            assert_eq!(__arm_mte_ptrdiff(base, tagged), -((16 * i) as i64));
            let chosen = __arm_mte_create_random_tag(p, 0xffff ^ bit);
            assert_eq!(chosen.addr(), tagged.addr());
            macro_rules! increments {
                ($($n:literal),*) => {
                    $({
                        let inc = __arm_mte_increment_tag::<$n, _>(tagged);
                        assert_eq!(inc.addr() & !TAG_MASK, p.addr());
                        assert_eq!((inc.addr() & TAG_MASK) >> 56, (i + $n) & 15);
                    })*
                };
            }
            increments!(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15);
            __arm_mte_set_tag(tagged);
            assert_eq!(__arm_mte_get_tag(p).addr(), tagged.addr());
        }
        for i in 0..16 {
            let p = base.add(i * 16);
            assert_eq!(__arm_mte_get_tag(p).addr(), p.addr() | (i << 56));
        }
        assert_eq!(munmap(page, 4096), 0);
    }
}

fn main() {
    unsafe {
        random();
        tags();
    }
    println!("64 random status checks and 16 MTE granules passed");
}
