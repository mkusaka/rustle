//! Unwind through a GNU assembly wrapper into a Rust cleanup landing pad.
#![feature(asm_unwind)]
use std::arch::asm;
use std::sync::atomic::{AtomicUsize, Ordering};

static DROPS: AtomicUsize = AtomicUsize::new(0);

struct Guard;
impl Drop for Guard {
    fn drop(&mut self) {
        DROPS.fetch_add(1, Ordering::Relaxed);
    }
}

#[inline(never)]
extern "C-unwind" fn callback(flag: usize) -> usize {
    if flag != 0 {
        std::panic::panic_any(91_u32);
    }
    42
}

#[inline(never)]
fn invoke(flag: usize) -> usize {
    let _guard = Guard;
    let result: usize;
    unsafe {
        #[cfg(target_arch = "riscv64")]
        asm!(
            "li s2, 0", "li s11, 0", "fmv.d.x fs0, zero", "fmv.d.x fs11, zero",
            "call {callback}",
            callback = sym callback,
            inlateout("a0") flag => result,
            out("s2") _, out("s11") _, out("fs0") _, out("fs11") _,
            clobber_abi("C"), options(may_unwind),
        );
        #[cfg(target_arch = "aarch64")]
        asm!(
            "mov x20, xzr", "mov x21, xzr", "mov x28, xzr",
            "fmov d8, xzr", "fmov d15, xzr",
            "bl {callback}",
            callback = sym callback,
            inlateout("x0") flag => result,
            out("x20") _, out("x21") _, out("x28") _, out("v8") _, out("v15") _,
            clobber_abi("C"), options(may_unwind),
        );
        #[cfg(target_arch = "x86_64")]
        asm!(
            "xor r12d, r12d", "xor r13d, r13d", "xor r14d, r14d", "xor r15d, r15d",
            "call {callback}",
            callback = sym callback,
            in("rdi") flag, lateout("rax") result,
            out("r12") _, out("r13") _, out("r14") _, out("r15") _,
            clobber_abi("C"), options(may_unwind),
        );
    }
    result
}

#[inline(never)]
fn no_return() -> ! {
    let _guard = Guard;
    unsafe {
        #[cfg(target_arch = "riscv64")]
        asm!(
            "call {callback}", "ebreak",
            callback = sym callback,
            in("a0") std::hint::black_box(1_usize), clobber_abi("C"), options(may_unwind, noreturn),
        );
        #[cfg(target_arch = "aarch64")]
        asm!(
            "bl {callback}", "brk #1",
            callback = sym callback,
            in("x0") std::hint::black_box(1_usize), clobber_abi("C"), options(may_unwind, noreturn),
        );
        #[cfg(target_arch = "x86_64")]
        asm!(
            "call {callback}", "ud2",
            callback = sym callback,
            in("rdi") std::hint::black_box(1_usize), clobber_abi("C"), options(may_unwind, noreturn),
        );
    }
}

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    assert_eq!(invoke(0), 42);
    for n in 1..=3 {
        let error = std::panic::catch_unwind(|| invoke(n)).unwrap_err();
        assert_eq!(error.downcast_ref::<u32>(), Some(&91));
        assert_eq!(DROPS.load(Ordering::Relaxed), n + 1);
    }
    assert_eq!(invoke(0), 42);
    assert_eq!(DROPS.load(Ordering::Relaxed), 5);
    let error = std::panic::catch_unwind(no_return).unwrap_err();
    assert_eq!(error.downcast_ref::<u32>(), Some(&91));
    assert_eq!(DROPS.load(Ordering::Relaxed), 6);
}
