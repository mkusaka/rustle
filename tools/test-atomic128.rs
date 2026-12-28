//! Check Cranelift's native 128-bit atomic paths with cmpxchg16b enabled.
#![feature(core_intrinsics)]
#![allow(internal_features)]
use core::intrinsics::{
    AtomicOrdering::SeqCst, atomic_load, atomic_store, atomic_xadd, atomic_xchg,
};

fn main() {
    let initial = u128::from(u64::MAX);
    let mut value = std::hint::black_box(0u128);
    // SAFETY: All operations use the same aligned u128 with exclusive access.
    unsafe {
        atomic_store::<_, { SeqCst }, false>(&mut value, initial);
        assert_eq!(atomic_xadd::<_, _, { SeqCst }>(&mut value, 1u128), initial);
        assert_eq!(atomic_load::<_, { SeqCst }, false>(&value), 1 << 64);
        assert_eq!(atomic_xchg::<_, { SeqCst }>(&mut value, !initial), 1 << 64);
    }
    assert_eq!(value, !initial);
}
