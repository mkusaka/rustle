// A successful update advances both halves together. Every observed pair
// must be a complete value from the modification order.
#![feature(integer_atomics)]
#![cfg_attr(outline_probe, feature(macro_metavar_expr_concat))]

// Exercise the staged compiler-builtins fallback even on CPUs with LSE.
// Keep the symbols Rust-mangled to avoid replacing system runtime helpers.
#[cfg(outline_probe)]
macro_rules! intrinsics {
    ($item:item) => {
        $item
    };
}
#[cfg(outline_probe)]
#[allow(dead_code, binary_asm_labels)]
mod outline;

#[cfg(outline_probe)]
fn cas(value: &AtomicU128, old: u128) -> Result<u128, u128> {
    // SAFETY: AtomicU128 provides a live, aligned, writable 16-byte location.
    let seen = unsafe { outline::__aarch64_cas16_acq_rel(old, old + STEP, value.as_ptr()) };
    if seen == old { Ok(seen) } else { Err(seen) }
}

#[cfg(not(outline_probe))]
fn cas(value: &AtomicU128, old: u128) -> Result<u128, u128> {
    value.compare_exchange_weak(old, old + STEP, AcqRel, Acquire)
}

use std::sync::{
    Barrier,
    atomic::{AtomicI128, AtomicU128, Ordering::*},
};
use std::thread;

const WORKERS: usize = 4;
const COUNT: usize = 4096;
const STEP: u128 = (1u128 << 64) + 1;

fn check(n: u128) -> usize {
    assert_eq!(n >> 64, n as u64 as u128);
    assert!(n as usize <= WORKERS * COUNT);
    n as usize
}

fn boundaries() {
    let high = 1u128 << 127;
    let u = AtomicU128::new(high);
    assert_eq!(u.fetch_min(high - 1, Relaxed), high);
    assert_eq!(u.fetch_max(u128::MAX, AcqRel), high - 1);
    assert_eq!(u.fetch_add(1, Acquire), u128::MAX);
    assert_eq!(u.fetch_sub(1, Release), 0);
    assert_eq!(u.fetch_and(high | 7, SeqCst), u128::MAX);
    assert_eq!(u.fetch_or(8, Relaxed), high | 7);
    assert_eq!(u.fetch_xor(5, SeqCst), high | 15);
    assert_eq!(u.fetch_nand(15, Relaxed), high | 10);
    assert_eq!(u.swap(42, SeqCst), !10);
    u.store(high, Release);
    assert_eq!(u.load(Acquire), high);

    let i = AtomicI128::new(i128::MIN);
    assert_eq!(i.fetch_max(i128::MAX, AcqRel), i128::MIN);
    assert_eq!(i.fetch_min(-1, SeqCst), i128::MAX);
    assert_eq!(i.fetch_max(i128::MIN, SeqCst), -1);
    assert_eq!(i.load(Relaxed), -1);
}

fn main() {
    boundaries();
    let value = AtomicU128::new(0);
    let barrier = Barrier::new(WORKERS);
    let mut tickets = thread::scope(|scope| {
        let workers: Vec<_> = (0..WORKERS)
            .map(|id| {
                let value = &value;
                let barrier = &barrier;
                scope.spawn(move || {
                    let mut out = Vec::with_capacity(COUNT);
                    barrier.wait();
                    for i in 0..COUNT {
                        let old = if (i + id) % 2 == 0 {
                            value.fetch_add(STEP, SeqCst)
                        } else {
                            let mut old = value.load(Acquire);
                            loop {
                                check(old);
                                match cas(value, old) {
                                    Ok(n) => break n,
                                    Err(n) => old = n,
                                }
                            }
                        };
                        out.push(check(old));
                    }
                    out
                })
            })
            .collect();
        workers
            .into_iter()
            .flat_map(|w| w.join().unwrap())
            .collect::<Vec<_>>()
    });
    tickets.sort_unstable();
    assert!(tickets.into_iter().eq(0..WORKERS * COUNT));
    assert_eq!(check(value.load(SeqCst)), WORKERS * COUNT);
}
