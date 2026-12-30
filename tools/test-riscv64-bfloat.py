"""Compare all bfloat16 payloads through RV64 Rust calls, C calls and callbacks."""
from rv64_abi import compare


LIB = """#![feature(f16b)]
use core::num::f16b;
#[inline(never)]
pub fn identity(x: f16b) -> f16b { x }
#[inline(never)]
pub extern "C" fn pick(_: f16b, _: f16b, _: f16b, _: f16b, _: f16b, _: f16b, _: f16b, _: f16b, x: f16b) -> f16b { x }
#[inline(never)]
pub extern "C" fn widen(x: f16b) -> f32 { x.into() }
#[repr(C)]
pub struct Pair(pub f16b, pub f16b);
#[inline(never)]
pub extern "C" fn flip(x: Pair) -> Pair { Pair(x.1, x.0) }
#[inline(never)]
pub extern "C" fn apply(x: f16b, f: extern "C" fn(f16b) -> f16b) -> f16b { f(x) }
"""

MAIN = """#![feature(f16b)]
use core::num::f16b;
use std::hint::black_box;
use bf::{identity, pick, widen, Pair, flip, apply};
#[inline(never)]
extern "C" fn invert(x: f16b) -> f16b { f16b::from_bits(!x.to_bits()) }
fn main() {
    for bits in 0..=u16::MAX {
        let x = f16b::from_bits(black_box(bits));
        let y = f16b::from_bits(!bits);
        assert_eq!(identity(x).to_bits(), bits);
        assert_eq!(apply(x, black_box(invert)).to_bits(), !bits);
        assert_eq!(pick(y, y, y, y, y, y, y, y, x).to_bits(), bits);
        assert_eq!(widen(x).to_bits(), u32::from(bits) << 16);
        let Pair(a, b) = flip(Pair(x, y));
        assert_eq!([a.to_bits(), b.to_bits()], [!bits, bits]);
    }
}
"""


if __name__ == "__main__":
    # Stock callers can require __truncsfbf2 when constructing f16b
    # from raw bits. Use a Rustle caller and a provider-side callback
    # for the opposite direction. Keep the unreliable cfg off.
    compare(__doc__, "bf", LIB, MAIN, "bfloat16", rustle_caller_only=True, unreliable_f16b=True)
