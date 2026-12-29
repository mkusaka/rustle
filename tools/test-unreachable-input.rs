//! Regression probes for rust-lang/rust issues 154904 and 161101.
#![allow(internal_features)]
#![feature(core_intrinsics, asm_unwind, async_drop, gen_blocks)]
#![allow(incomplete_features, unreachable_code, unused_must_use)]

pub fn divergent(value: &!) {
    unsafe { core::arch::asm!("/* {} */", in(reg) *value, options(may_unwind)) }
}

pub async fn discard() {
    async gen {
        gen { yield };
        yield
    };
}

// The mismatched branch is unreachable for well-defined callers. Lower it
// without reading a nonexistent value or discarding the other branch.
pub unsafe fn reshape<const N: usize, const M: usize>(x: [u32; N], take: bool) -> [u32; M] {
    if take {
        unsafe { core::intrinsics::transmute_unchecked(x) }
    } else {
        [42; M]
    }
}

pub fn different_lengths() -> ([u32; 3], [u32; 7]) {
    unsafe { (reshape([1; 7], false), reshape([2; 3], false)) }
}

#[unsafe(no_mangle)]
pub unsafe fn narrowing(x: u32) -> u16 {
    unsafe { core::intrinsics::transmute_unchecked(x) }
}
