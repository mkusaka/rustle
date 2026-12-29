//! The well-known C-unwind path and Win64 must run the same cleanup.
use std::cell::Cell;
use std::hint::black_box;
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::sync::atomic::{AtomicU64, Ordering::SeqCst};

// Each case runs on the main thread and resets the counters before calling.
static CALLS: AtomicU64 = AtomicU64::new(0);
static TAG: AtomicU64 = AtomicU64::new(0);
static ORDER: AtomicU64 = AtomicU64::new(0);

struct Tagged(u64);

impl Drop for Tagged {
    #[inline(always)]
    fn drop(&mut self) {
        CALLS.fetch_add(1, SeqCst);
        TAG.store(self.0, SeqCst);
    }
}

struct Step(u64);

impl Drop for Step {
    fn drop(&mut self) {
        ORDER.store(ORDER.load(SeqCst) * 10 + self.0, SeqCst);
    }
}

struct Guard<'a>(&'a Cell<u64>, u64);

impl Drop for Guard<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get() * 10 + self.1);
    }
}

macro_rules! exercise {
    ($name:ident, $abi:literal) => {
        mod $name {
            use super::*;

            // Keep the tag in the first SysV argument position. An ELF
            // landing pad cannot rely on RDI surviving a Win64 unwind.
            #[unsafe(export_name = concat!("rustle_raise_", stringify!($name)))]
            #[inline(never)]
            pub extern $abi fn raise(fail: bool) {
                if fail {
                    resume_unwind(Box::new(42u64));
                }
            }

            #[unsafe(export_name = concat!("rustle_tag_", stringify!($name)))]
            #[inline(never)]
            pub extern "C-unwind" fn probe(tag: u64, fail: bool) {
                let _guard = Tagged(tag);
                raise(fail);
            }

            pub fn check_tag(fail: bool) {
                CALLS.store(0, SeqCst);
                TAG.store(0, SeqCst);
                let result = catch_unwind(|| probe(black_box(1234567), black_box(fail)));
                assert_eq!(CALLS.load(SeqCst), 1, "{} cleanup count", $abi);
                assert!(TAG.load(SeqCst) == 1234567, "{} cleanup tag", $abi);
                if fail {
                    assert_eq!(result.unwrap_err().downcast_ref::<u64>(), Some(&42));
                } else {
                    result.unwrap();
                }
            }

            // Mix integer and floating registers and pass the last three
            // arguments beyond Win64's four register positions.
            #[inline(never)]
            extern $abi fn callee(
                a: u64,
                b: f64,
                c: u64,
                d: f64,
                e: u64,
                fail: bool,
                step: u64,
            ) -> u64 {
                let _callee = Step(step);
                let total = a + b as u64 + c + d as u64 + e;
                if fail {
                    resume_unwind(Box::new(total));
                }
                total
            }

            #[inline(never)]
            fn caller(indirect: bool, fail: bool) -> u64 {
                let _caller = Step(2);
                if indirect {
                    let ptr: extern $abi fn(u64, f64, u64, f64, u64, bool, u64) -> u64 = callee;
                    black_box(ptr)(10, 3.0, 7, 1.0, 21, fail, 1)
                } else {
                    callee(10, 3.0, 7, 1.0, 21, fail, 1)
                }
            }

            pub fn check(indirect: bool, fail: bool) {
                ORDER.store(0, SeqCst);
                let result = catch_unwind(|| caller(indirect, fail));
                assert_eq!(
                    ORDER.load(SeqCst),
                    12,
                    "{} indirect={} fail={}",
                    $abi,
                    indirect,
                    fail
                );
                if fail {
                    assert_eq!(result.unwrap_err().downcast_ref::<u64>(), Some(&42));
                } else {
                    assert_eq!(result.unwrap(), 42);
                }
            }
        }
    };
}

exercise!(control, "C-unwind");
exercise!(windows, "win64-unwind");

// Win64 places the hidden return pointer in RCX and shifts the explicit
// arguments one position. Unwind from a SysV child through that same frame.
#[repr(C)]
#[derive(Debug, PartialEq)]
struct Triple(u64, u64, u64);

#[inline(never)]
extern "C-unwind" fn nested(value: u64, fail: bool, drops: &Cell<u64>) -> u64 {
    let _child = Guard(drops, 1);
    if fail {
        resume_unwind(Box::new(value));
    }
    value
}

#[inline(never)]
extern "win64-unwind" fn aggregate(
    a: f64,
    b: u64,
    c: f64,
    d: u64,
    fail: bool,
    drops: &Cell<u64>,
) -> Triple {
    let _parent = Guard(drops, 2);
    Triple(a as u64 + b, c as u64, nested(d, fail, drops))
}

fn check_aggregate(fail: bool) {
    let drops = Cell::new(0);
    let result = catch_unwind(AssertUnwindSafe(|| {
        let _caller = Guard(&drops, 3);
        let ptr: extern "win64-unwind" fn(f64, u64, f64, u64, bool, &Cell<u64>) -> Triple =
            aggregate;
        black_box(ptr)(4.0, 3, 1.0, 29, fail, &drops)
    }));
    assert_eq!(drops.get(), 123);
    if fail {
        assert_eq!(result.unwrap_err().downcast_ref::<u64>(), Some(&29));
    } else {
        assert_eq!(result.unwrap(), Triple(7, 1, 29));
    }
}

// The inner SysV function can destroy registers the Win64 frame must
// restore on a normal return. Check both ends of the nonvolatile XMM range.
std::arch::global_asm!(
    r#"
    .text
    .globl rustle_sysv_clobber
    .hidden rustle_sysv_clobber
    .type rustle_sysv_clobber,@function
rustle_sysv_clobber:
    xor edi, edi
    xor esi, esi
    pxor xmm6, xmm6
    pxor xmm15, xmm15
    ret
    .size rustle_sysv_clobber, .-rustle_sysv_clobber

    .globl rustle_probe
    .hidden rustle_probe
    .type rustle_probe,@function
rustle_probe:
    sub rsp, 40
    mov edi, 23
    mov esi, 57
    pcmpeqd xmm6, xmm6
    pcmpeqd xmm15, xmm15
    psllw xmm15, 1
    call rustle_win_preserve
    add rsp, 40
    cmp rdi, 23
    jne .Lmismatch
    cmp rsi, 57
    jne .Lmismatch
    pcmpeqd xmm0, xmm0
    pcmpeqb xmm6, xmm0
    pmovmskb eax, xmm6
    cmp eax, 65535
    jne .Lmismatch
    psllw xmm0, 1
    pcmpeqb xmm15, xmm0
    pmovmskb eax, xmm15
    cmp eax, 65535
    jne .Lmismatch
    mov eax, 1
    ret
.Lmismatch:
    xor eax, eax
    ret
    .size rustle_probe, .-rustle_probe
"#
);

unsafe extern "C" {
    fn rustle_probe() -> u32;
    fn rustle_sysv_clobber();
}

#[unsafe(no_mangle)]
pub extern "win64-unwind" fn rustle_win_preserve() {
    // SAFETY: the assembly uses only volatile SysV registers.
    unsafe { rustle_sysv_clobber() }
}

fn main() {
    // SAFETY: the probe takes no inputs and reserves 32 bytes of Win64
    // home space plus 8 bytes for 16-byte pre-call stack alignment.
    assert_eq!(unsafe { rustle_probe() }, 1);
    for fail in [false, true] {
        control::check_tag(fail);
        windows::check_tag(fail);
        check_aggregate(fail);
    }
    for indirect in [false, true] {
        for fail in [false, true] {
            control::check(indirect, fail);
            windows::check(indirect, fail);
        }
    }
}
