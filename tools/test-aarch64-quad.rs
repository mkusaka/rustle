#![feature(f16, f128)]
use std::hint::black_box;
use std::io::{BufWriter, Write};

fn main() {
    let mut out = BufWriter::new(std::io::stdout().lock());
    let sign = 1u128 << 127;
    let tiny = f128::MIN_POSITIVE.to_bits();
    let inf = f128::INFINITY.to_bits();
    let one = 1.0f128.to_bits();
    let mut inputs = Vec::new();
    for bits in [
        0,
        1,
        tiny - 1,
        tiny,
        tiny + 1,
        one - 2,
        one,
        one + 1,
        0.5f128.to_bits(),
        1.5f128.to_bits(),
        2.5f128.to_bits(),
        inf - 1,
        inf,
        inf + 1,
        f128::NAN.to_bits(),
        inf | 0x12345,
    ] {
        inputs.extend([bits, bits | sign]);
    }
    let mut check = |a, b| {
        let x = black_box(f128::from_bits(a));
        let y = black_box(f128::from_bits(b));
        // The fused result of (1+epsilon)*(1-epsilon)-1 is nonzero.
        for value in [
            x + y,
            x - y,
            x * y,
            x / y,
            x % y,
            x.mul_add(y, -1.0),
            x.minimum(y),
            x.maximum(y),
            x.midpoint(y),
            x.sqrt(),
            x.round(),
            x.round_ties_even(),
            x.floor(),
            x.ceil(),
            x.trunc(),
            x.fract(),
            x.next_up(),
            x.next_down(),
            x.abs(),
            x.copysign(y),
            (x as f64) as f128,
            (x as f32) as f128,
            (x as f16) as f128,
        ] {
            let bits = if value.is_nan() {
                f128::NAN.to_bits()
            } else {
                value.to_bits()
            };
            out.write_all(&bits.to_le_bytes()).unwrap();
        }
    };
    for &a in &inputs {
        for &b in &inputs {
            check(a, b);
        }
    }
    let mut word = 1u128;
    for _ in 0..1024 {
        let next = word
            .wrapping_mul(0xda942042e4dd58b5_5851f42d4c957f2d)
            .wrapping_add(1);
        check(word, next);
        word = next;
    }
    out.flush().unwrap();
}
