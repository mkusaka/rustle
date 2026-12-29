//! Regression probes for rust-lang/rust issues 154904 and 161101.
#![feature(asm_unwind, async_drop, gen_blocks)]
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
