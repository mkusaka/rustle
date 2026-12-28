//! Verify exact cleanup order across Rust, C and assembly frames.
use std::arch::asm;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

type Callback = extern "C-unwind" fn(usize) -> usize;
unsafe extern "C-unwind" {
    fn nested_bridge(f: Callback, flag: usize, marker: usize) -> usize;
}

static LOG: AtomicUsize = AtomicUsize::new(0);

#[unsafe(no_mangle)]
extern "C" fn rust_record(n: usize) {
    LOG.store(LOG.load(Relaxed) * 10 + n, Relaxed);
}

struct Guard(usize);
impl Drop for Guard {
    fn drop(&mut self) {
        rust_record(self.0);
    }
}

#[inline(never)]
extern "C-unwind" fn bottom(flag: usize) -> usize {
    let _guard = Guard(6);
    if flag != 0 {
        std::panic::panic_any(flag);
    }
    40
}

#[inline(never)]
extern "C-unwind" fn inner(flag: usize) -> usize {
    let _guard = Guard(4);
    unsafe { nested_bridge(bottom, flag, 5) }
}

#[inline(never)]
extern "C-unwind" fn middle(flag: usize) -> usize {
    let _guard = Guard(3);
    let result;
    unsafe {
        asm!(
            "xor r12d, r12d", "xor r13d, r13d", "call {inner}",
            inner = sym inner, in("rdi") flag, lateout("rax") result,
            out("r12") _, out("r13") _, clobber_abi("C"), options(may_unwind),
        );
    }
    result
}

#[inline(never)]
fn outer(flag: usize) -> usize {
    let _guard = Guard(1);
    unsafe { nested_bridge(middle, flag, 2) }
}

pub fn check() {
    for flag in [0, 12, 19, 0] {
        LOG.store(0, Relaxed);
        let result = std::panic::catch_unwind(|| outer(flag));
        assert_eq!(LOG.load(Relaxed), 654321);
        if flag == 0 {
            assert_eq!(result.unwrap(), 42);
        } else {
            assert_eq!(result.unwrap_err().downcast_ref::<usize>(), Some(&flag));
        }
    }
}
