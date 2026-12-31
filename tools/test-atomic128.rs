//! Exercise local and global x86-64 cmpxchg16b and GNU libatomic fallbacks.
#![feature(core_intrinsics, sync_unsafe_cell)]
#![allow(internal_features)]
use core::cell::SyncUnsafeCell;
use core::intrinsics::{
    AtomicOrdering::{AcqRel, Acquire, Relaxed, Release, SeqCst},
    atomic_and, atomic_cxchg, atomic_load, atomic_max, atomic_min, atomic_nand, atomic_or,
    atomic_store, atomic_umax, atomic_umin, atomic_xadd, atomic_xchg, atomic_xor, atomic_xsub,
};

#[cfg_attr(not(rustle_libatomic), target_feature(enable = "cmpxchg16b"))]
fn operations() {
    let initial = u128::from(u64::MAX);
    let mut value = std::hint::black_box(0u128);
    // SAFETY: All operations use aligned, writable storage with exclusive access.
    unsafe {
        atomic_store::<_, { Release }, false>(&mut value, initial);
        assert_eq!(atomic_xadd::<_, _, { AcqRel }>(&mut value, 1u128), initial);
        assert_eq!(atomic_load::<_, { Acquire }, false>(&value), 1 << 64);
        assert_eq!(atomic_xchg::<_, { SeqCst }>(&mut value, !initial), 1 << 64);
        assert_eq!(atomic_xsub::<_, _, { SeqCst }>(&mut value, 1u128), !initial);
        assert_eq!(value, !initial - 1);
        let top = 1u128 << 127;
        let both = top | 9;
        atomic_store::<_, { SeqCst }, false>(&mut value, both);
        assert_eq!(atomic_umin::<_, { SeqCst }>(&mut value, 9), both);
        assert_eq!(atomic_umax::<_, { SeqCst }>(&mut value, both), 9);
        assert_eq!(atomic_and::<_, _, { SeqCst }>(&mut value, 0xfu128), both);
        assert_eq!(atomic_or::<_, _, { SeqCst }>(&mut value, top), 9);
        assert_eq!(atomic_xor::<_, _, { SeqCst }>(&mut value, 1u128), both);
        assert_eq!(atomic_nand::<_, _, { SeqCst }>(&mut value, top), top | 8);
        assert_eq!(
            atomic_cxchg::<_, { SeqCst }, { Relaxed }>(&mut value, !top, 42),
            (!top, true)
        );
        assert_eq!(
            core::intrinsics::atomic_cxchgweak::<_, { AcqRel }, { Acquire }>(&mut value, top, 1),
            (42, false)
        );
        assert_eq!(value, 42);
        let mut signed = -3i128;
        assert_eq!(atomic_max::<_, { SeqCst }>(&mut signed, 2), -3);
        assert_eq!(atomic_min::<_, { SeqCst }>(&mut signed, i128::MIN), 2);
        assert_eq!(signed, i128::MIN);
    }
}

#[cfg_attr(not(rustle_libatomic), target_feature(enable = "cmpxchg16b"))]
fn increment(counter: &SyncUnsafeCell<u128>) {
    for _ in 0..1024 {
        // SAFETY: All concurrent accesses are aligned atomics of the same width.
        unsafe {
            atomic_xadd::<_, _, { Relaxed }>(counter.get(), (1u128 << 64) + 1);
        }
    }
}

#[cfg_attr(rustle_libatomic, allow(unused_unsafe))]
fn main() {
    #[cfg(target_arch = "x86_64")]
    if !cfg!(rustle_libatomic) && !is_x86_feature_detected!("cmpxchg16b") {
        return;
    }
    // SAFETY: The runtime check covers this function and all worker threads.
    unsafe { operations() };
    let mut counter = SyncUnsafeCell::new(0u128);
    std::thread::scope(|scope| {
        for _ in 0..4 {
            scope.spawn(|| unsafe { increment(&counter) });
        }
    });
    assert_eq!(*counter.get_mut(), 4096 * ((1u128 << 64) + 1));
}
