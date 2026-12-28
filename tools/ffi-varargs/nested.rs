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
    check_destructor();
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

// Enter cleanup via a trait object's destructor on an otherwise normal
// callback return. Its fields and the surrounding Rust and C frames must
// still be destroyed, even when the destructor doesn't return.
trait Erased {}

struct LateDrop {
    mode: usize,
    _field: Guard,
}

impl Erased for LateDrop {}

impl Drop for LateDrop {
    fn drop(&mut self) {
        rust_record(5);
        match self.mode {
            0 => {}
            1 => std::panic::panic_any(self.mode),
            _ => std::panic::resume_unwind(Box::new(self.mode)),
        }
    }
}

#[inline(never)]
extern "C-unwind" fn drop_on_return(mode: usize) -> usize {
    let _frame = Guard(3);
    let object: Box<dyn Erased> = Box::new(LateDrop {
        mode,
        _field: Guard(4),
    });
    let _erased = std::hint::black_box(object);
    41
}

fn check_destructor() {
    for mode in [0, 1, 2, 0] {
        LOG.store(0, Relaxed);
        let result = std::panic::catch_unwind(|| {
            let _outer = Guard(1);
            unsafe { nested_bridge(drop_on_return, mode, 2) }
        });
        assert_eq!(LOG.load(Relaxed), 54321);
        if mode == 0 {
            assert_eq!(result.unwrap(), 42);
        } else {
            assert_eq!(result.unwrap_err().downcast_ref::<usize>(), Some(&mode));
        }
    }
}
