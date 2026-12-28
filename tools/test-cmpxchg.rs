//! stdarch dispatch can select this function without a crate-wide CPU flag.
use std::arch::x86_64::cmpxchg16b;
use std::sync::atomic::Ordering::{Acquire, SeqCst};

fn main() {
    if !is_x86_feature_detected!("cmpxchg16b") {
        return;
    }
    let before = (1u128 << 98) | 17;
    let after = !before;
    let mut value = before;
    // SAFETY: The CPU feature was detected, u128 is 16-byte aligned on
    // this target, and all accesses are exclusive.
    unsafe {
        assert_eq!(cmpxchg16b(&mut value, after, 5, SeqCst, Acquire), before);
        assert_eq!(
            cmpxchg16b(&mut value, before, after, SeqCst, Acquire),
            before
        );
    }
    assert_eq!(value, after);
}
