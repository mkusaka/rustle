#![feature(f16)]

// The exact product plus addend is 67141635 / 2^29, just 3 / 2^29
// above the midpoint between binary16 values 0x3000 and 0x3001.
// Rounding to binary32 first lands on that midpoint.
#[inline(never)]
fn product(a: f16, b: f16, c: f16) -> f16 {
    a.mul_add(b, c)
}

fn main() {
    let [a, b, c] = std::hint::black_box([0x520b, 0x00e9, 0x2ff6]).map(f16::from_bits);
    println!("{:04x}", product(a, b, c).to_bits());
}
