//! Keep the public hint's drop semantics and the intrinsic's no-drop contract.
#![feature(core_intrinsics, f16, f128)]
#![allow(internal_features)]
use std::cell::Cell;
use std::hint::{black_box, select_unpredictable};

#[unsafe(no_mangle)]
#[inline(never)]
fn choose_word(yes: u64, no: u64, condition: bool) -> u64 {
    std::intrinsics::select_unpredictable(condition, yes, no)
}

struct Watch<'a>(&'a Cell<u32>, u32);

impl Drop for Watch<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get() + self.1);
    }
}

fn main() {
    for q in black_box([false, true]) {
        let n = if q { 2 } else { 5 };
        assert_eq!(choose_word(2, 5, q), n);
        let large = 1u128 << 119;
        assert_eq!(select_unpredictable(q, large, 5), if q { large } else { 5 });
        let bits = 0xfc01u16;
        let half = select_unpredictable(q, f16::from_bits(bits), -0.);
        assert_eq!(half.to_bits(), if q { bits } else { 0x8000 });
        let quad = select_unpredictable(q, -0f128, 0.);
        assert_eq!(quad.to_bits(), u128::from(q) << 127);
        let s = std::intrinsics::select_unpredictable(q, "two", "five");
        assert_eq!(s, if q { "two" } else { "five" });
        let dropped = Cell::new(0);
        let val = select_unpredictable(q, Watch(&dropped, 2), Watch(&dropped, 5));
        assert_eq!(dropped.get(), 7 - n as u32);
        drop(val);
        assert_eq!(dropped.get(), 7);
        let val = std::intrinsics::select_unpredictable(q, Watch(&dropped, 2), Watch(&dropped, 5));
        assert_eq!(dropped.get(), 7);
        drop(val);
        assert_eq!(dropped.get(), 7 + n as u32);
        let array = select_unpredictable(q, [2u64; 37], [5; 37]);
        assert_eq!(array, [n; 37]);
    }
}
