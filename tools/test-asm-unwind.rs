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
