#![feature(f16, portable_simd)]

use std::simd::{Simd, StdFloat};

// The exact product plus addend is 67141635 / 2^29, just 3 / 2^29
// above the midpoint between binary16 values 0x3000 and 0x3001.
// Rounding to binary32 first lands on that midpoint.
#[inline(never)]
fn product(a: f16, b: f16, c: f16) -> f16 {
    a.mul_add(b, c)
}

#[inline(never)]
fn lanes<const N: usize>(a: [f16; N], b: [f16; N], c: [f16; N]) -> [u16; N] {
    Simd::from_array(a)
        .mul_add(Simd::from_array(b), Simd::from_array(c))
        .to_array()
        .map(f16::to_bits)
}

fn main() {
    let [a, b, c] = std::hint::black_box([0x520b, 0x00e9, 0x2ff6]).map(f16::from_bits);
    let scalar = product(a, b, c).to_bits();
    let odd = lanes([a, -a, -0.0], [b, b, 1.0], [c, -c, -0.0]);
    let even = lanes([a, -a, 0.0, 1.0], [b, b, -1.0, 2.0], [c, -c, 0.0, 1.0]);
    println!("{scalar:04x} {odd:04x?} {even:04x?}");
}
