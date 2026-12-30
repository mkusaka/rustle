#![feature(f16, f128)]
use std::hint::black_box;
use std::io::{BufWriter, Write};

// Binary128 holds the exact midpoint of every adjacent pair of finite
// binary32 or binary64 values. The nearest two binary128 neighbours
// distinguish a direct narrowing from one through an intermediate format.
fn boundaries() {
    macro_rules! check {
        ($float:ty, $bits:ty, $frac:expr) => {{
            let one: $bits = 1 << $frac;
            let exponent_end = <$float>::INFINITY.to_bits() >> $frac;
            for exponent in 0..exponent_end {
                for fraction in [0, 1, one / 2, one - 2, one - 1] {
                    let lo = exponent * one + fraction;
                    let lower = <$float>::from_bits(lo) as f128;
                    let next = if lo + 1 == <$float>::INFINITY.to_bits() {
                        // Carry the mantissa across the overflow threshold.
                        lower + (lower - (<$float>::from_bits(lo - 1) as f128))
                    } else {
                        <$float>::from_bits(lo + 1) as f128
                    };
                    let midpoint = black_box((lower + next) * 0.5);
                    let expected = [lo, lo + (lo & 1), lo + 1];
                    for sign in [
                        0,
                        <$float>::NEG_INFINITY.to_bits() ^ <$float>::INFINITY.to_bits(),
                    ] {
                        let values = [midpoint.next_down(), midpoint, midpoint.next_up()];
                        let actual = values
                            .map(|v| if sign == 0 { v } else { -v })
                            .map(|v| (black_box(v) as $float).to_bits());
                        assert_eq!(actual, expected.map(|v| v | sign), "lo={lo:x}");
                    }
                }
            }
        }};
    }
    check!(f32, u32, 23);
    check!(f64, u64, 52);
}

fn emit(out: &mut impl Write, value: f128) {
    let bits = if value.is_nan() {
        f128::NAN.to_bits()
    } else {
        value.to_bits()
    };
    out.write_all(&bits.to_le_bytes()).unwrap();
}

fn main() {
    boundaries();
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
        // Sign operations must preserve the payload, even for signaling NaNs.
        assert_eq!(x.abs().to_bits(), a & !sign);
        assert_eq!(x.copysign(y).to_bits(), (a & !sign) | (b & sign));
        assert_eq!((-x).to_bits(), a ^ sign);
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
            emit(&mut out, value);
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
    #[cfg(target_env = "gnu")]
    math(&mut out);
    half_math(&mut out);
    out.flush().unwrap();
}

// Binary16 has no cbrt method. Include it only for binary128.
macro_rules! results {
    ($x:ident, $y:ident $(, $extra:expr)*) => {{
        let (sin, cos) = $x.sin_cos();
        [
            $x.powf($y),
            $x.exp(),
            $x.exp2(),
            $x.ln(),
            $x.log($y),
            $x.log2(),
            $x.log10(),
            $($extra,)*
            $x.hypot($y),
            $x.sin(),
            $x.cos(),
            $x.tan(),
            $x.asin(),
            $x.acos(),
            $x.atan(),
            $x.atan2($y),
            sin,
            cos,
            $x.exp_m1(),
            $x.ln_1p(),
            $x.sinh(),
            $x.cosh(),
            $x.tanh(),
            $x.asinh(),
            $x.acosh(),
            $x.atanh(),
            $x.gamma(),
            $x.ln_gamma().0,
            $x.erf(),
            $x.erfc(),
        ]
    }};
}

fn half_math(out: &mut impl Write) {
    // Rotate and translate so each operand covers every bit pattern.
    for bits in 0..=u16::MAX {
        let x = black_box(f16::from_bits(bits));
        let y = black_box(f16::from_bits(bits.rotate_left(7).wrapping_add(3)));
        for v in results!(x, y) {
            let bits = if v.is_nan() {
                f16::NAN.to_bits()
            } else {
                v.to_bits()
            };
            out.write_all(&bits.to_le_bytes()).unwrap();
        }
    }
}

// Of the two tested targets, only GNU/Linux reports reliable binary128
// math. Exercise the same target library with both compilers.
#[cfg(target_env = "gnu")]
fn math(out: &mut impl Write) {
    let values = [
        0.0f128,
        -0.0,
        f128::from_bits(1),
        f128::MIN_POSITIVE,
        -1.0,
        1.0,
        0.5,
        -0.5,
        2.0,
        -2.0,
        1.0 + f128::EPSILON,
        1.0 - f128::EPSILON,
        f128::MAX,
        f128::NEG_INFINITY,
        f128::INFINITY,
        f128::NAN,
    ];
    // All ordered pairs of the 16 boundary values, then 256 ordinary
    // argument pairs inside and outside the inverse-function domains.
    for i in 0..512 {
        let x = black_box(if i < 256 {
            values[i / 16]
        } else {
            ((i - 256) as i32 - 128) as f128 / 31.0
        });
        let y = black_box(if i < 256 {
            values[i % 16]
        } else {
            ((i - 256) as i32 - 56) as f128 / 13.0
        });
        for v in results!(x, y, x.cbrt()) {
            emit(out, v);
        }
    }
}
