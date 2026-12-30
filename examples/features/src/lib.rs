//! End-to-end checks for mixed target code generation.
//!
//! ```
//! let mut value = 41;
//! rustle_features::transform(&mut value, 3);
//! assert_eq!(value, 42);
//! ```

#[inline(never)]
pub fn transform(value: &mut u8, mask: u8) {
    *value ^= mask;
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[cfg(target_arch = "x86_64")]
    core::arch::global_asm!(
        ".text",
        ".globl rustle_increment",
        "rustle_increment:",
        "lea eax, [rdi + 1]",
        "ret"
    );

    #[cfg(target_arch = "aarch64")]
    core::arch::global_asm!(
        ".text",
        ".globl rustle_increment",
        "rustle_increment:",
        "add w0, w0, #1",
        "ret"
    );

    #[test]
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    fn host_tools_and_assembly() {
        unsafe extern "C" {
            fn rustle_increment(n: u32) -> u32;
        }
        let mut n: u32 = env!("RUSTLE_FEATURE_TEST").parse().unwrap();
        // SAFETY: The assembly uses the C ABI (edi/eax on x86-64, w0 on ARM64).
        n = unsafe { rustle_increment(n) };
        assert_eq!(n, rustle_maker::answer!());
        // SAFETY: the single instruction only changes the supplied register and flags.
        #[cfg(target_arch = "x86_64")]
        unsafe { core::arch::asm!("dec {0:e}", inout(reg) n, options(nostack, nomem)) };
        #[cfg(target_arch = "aarch64")]
        unsafe {
            core::arch::asm!("sub {0:w}, {0:w}, #1", inout(reg) n, options(nostack, nomem));
        }
        assert_eq!(n, 41);
    }

    #[test]
    fn async_dispatch() {
        use std::future::{Future, ready};
        use std::task::{Context, Poll, Waker};
        let operation = async {
            let mut data = ready(vec![41u8; 128]).await;
            for value in &mut data {
                transform(value, 3);
            }
            data.into_iter().map(u64::from).sum::<u64>()
        };
        let mut task = std::pin::pin!(operation);
        let mut cx = Context::from_waker(Waker::noop());
        assert_eq!(task.as_mut().poll(&mut cx), Poll::Ready(42 * 128));
    }

    #[test]
    fn threads_tls_and_atomics() {
        thread_local! { static LOCAL: std::cell::Cell<usize> = const { std::cell::Cell::new(0) }; }
        let total = AtomicUsize::new(0);
        std::thread::scope(|scope| {
            for n in 1..=6 {
                let counter = &total;
                scope.spawn(move || {
                    LOCAL.set(n);
                    counter.fetch_add(LOCAL.get(), Ordering::SeqCst);
                });
            }
        });
        assert_eq!(total.load(Ordering::SeqCst), 21);
        assert_eq!(LOCAL.get(), 0);
    }

    #[test]
    fn trait_objects_and_const_generics() {
        fn reduce<const N: usize>(input: [u128; N], op: &dyn Fn(u128) -> u128) -> u128 {
            input.into_iter().map(op).sum()
        }
        let base = std::hint::black_box(1u128 << 80);
        let double: Box<dyn Fn(u128) -> u128> = Box::new(|n| n * 2);
        assert_eq!(reduce([base, 20, 1], double.as_ref()), (1 << 81) + 42);
    }

    #[test]
    fn native_c_abi() {
        unsafe extern "C" {
            fn strlen(s: *const std::ffi::c_char) -> usize;
        }
        // SAFETY: a C string literal has a trailing NUL and static storage.
        assert_eq!(unsafe { strlen(c"rustle".as_ptr()) }, 6);
    }

    #[test]
    #[cfg(target_arch = "x86_64")]
    fn vector_instructions() {
        use std::arch::x86_64::*;
        let input = std::hint::black_box([1i32, 2, -1, 41]);
        let mut output = [0i32; 4];
        // SAFETY: SSE2 is baseline on x86-64. Both arrays hold 16 bytes,
        // and the intrinsics accept unaligned addresses.
        unsafe {
            let lanes = _mm_loadu_si128(input.as_ptr().cast());
            let sum = _mm_add_epi32(lanes, _mm_set1_epi32(1));
            _mm_storeu_si128(output.as_mut_ptr().cast(), sum);
        }
        assert_eq!(output, [2, 3, 0, 42]);
    }

    #[test]
    #[cfg(target_arch = "aarch64")]
    fn vector_instructions() {
        use std::arch::aarch64::*;
        let input = std::hint::black_box([1i32, 2, -1, 41]);
        let mut output = [0i32; 4];
        // SAFETY: The Linux ARM64 target enables NEON. Both arrays contain
        // all four i32 lanes required by the load and store.
        unsafe {
            let lanes = vld1q_s32(input.as_ptr());
            let sum = vaddq_s32(lanes, vdupq_n_s32(1));
            vst1q_s32(output.as_mut_ptr(), sum);
        }
        assert_eq!(output, [2, 3, 0, 42]);
    }

    #[test]
    #[should_panic(expected = "intentional")]
    fn panic_harness() {
        panic!("intentional");
    }

    #[cfg(panic = "unwind")]
    #[test]
    fn destructor_on_unwind() {
        struct Guard<'a>(&'a AtomicUsize);
        impl Drop for Guard<'_> {
            fn drop(&mut self) {
                self.0.fetch_add(1, Ordering::SeqCst);
            }
        }
        let dropped = AtomicUsize::new(0);
        let result = std::panic::catch_unwind(|| {
            let _guard = Guard(&dropped);
            panic!("caught");
        });
        assert!(result.is_err());
        assert_eq!(dropped.load(Ordering::SeqCst), 1);
    }
}
