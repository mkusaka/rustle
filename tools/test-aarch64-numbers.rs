// Build with the pinned nightly. All values pass through safe Rust interfaces.
#![feature(f16, f128, float_conversions, portable_simd)]

use std::hint::black_box;
use std::simd::{Simd, prelude::*};

// Each midpoint of adjacent finite binary16 magnitudes is exact in f32.
// At the last transition, 65536 stands in for the next power of two,
// so the midpoint 65520 ties toward infinity. Include both signs.
fn narrowing() {
    for i in 0..0x7c00u16 {
        let a = f16::from_bits(i) as f32;
        let b = if i == 0x7bff {
            65536.0
        } else {
            f16::from_bits(i + 1) as f32
        };
        let mid = black_box((a + b) * 0.5);
        for sign in [0, 0x8000] {
            let expected = [i, i + (i & 1), i + 1].map(|v| v | sign);
            let x = if sign == 0 { mid } else { -mid };
            macro_rules! around {
                ($v:expr) => {{
                    let v = black_box($v);
                    let mut values = [v.next_down(), v, v.next_up()];
                    if sign != 0 {
                        values.reverse();
                    }
                    assert_eq!(values.map(|f| (f as f16).to_bits()), expected, "{i:04x}");
                    values
                }};
            }
            let p = around!(x);
            let q = around!(x as f64);
            around!(x as f128);
            assert_eq!(
                Simd::from_array(p).cast::<f16>().to_bits().to_array(),
                expected
            );
            assert_eq!(
                Simd::from_array(q).cast::<f16>().to_bits().to_array(),
                expected
            );
        }
    }
}

fn binary16() {
    for bits in 0..=u16::MAX {
        let h = black_box(f16::from_bits(bits));
        if h.is_finite() {
            // Every finite binary16 value fits in i32 and is exactly representable as f32.
            let expected = black_box(h as f32) as i32;
            assert_eq!(black_box(h as i128), i128::from(expected), "{bits:04x}");
        }
    }

    // Each exact product plus addend lies just off a binary16 midpoint.
    // Rounding to binary32 first can change the nearest binary16 result.
    for (x, y, z, expected) in [
        (0x72e0, 0x26a0, 0x80e3, 0x5db1),
        (0x7a60, 0x3520, 0x8263, 0x7415),
        (0xb3e0, 0xf9a0, 0x8de3, 0x7189),
        (0xcf56, 0xd562, 0xb361, 0x68ef),
        (0xf6a0, 0x2de0, 0x01a3, 0xe8dd),
    ] {
        let [a, b, c] = black_box([x, y, z]).map(f16::from_bits);
        assert_eq!(a.mul_add(b, c).to_bits(), expected);
    }
}

// Sign operations preserve the quiet bit and payload of signaling NaNs.
fn sign_bits() {
    for group in 0..8192u16 {
        let bits = black_box(std::array::from_fn(|lane| group * 8 + lane as u16));
        let signs = bits.map(|v| v.wrapping_mul(127).rotate_left(7));
        let x = Simd::<f16, 8>::from_bits(Simd::from_array(bits));
        let y = Simd::<f16, 8>::from_bits(Simd::from_array(signs));
        let copied = x.copysign(y).to_bits();
        let magnitude = x.abs().to_bits();
        let negated = (-x).to_bits();
        for (i, b) in bits.into_iter().enumerate() {
            let value = black_box(f16::from_bits(b));
            let sign = black_box(f16::from_bits(signs[i]));
            let expected = [(b & 0x7fff) | (signs[i] & 0x8000), b & 0x7fff, b ^ 0x8000];
            let scalar = [
                value.copysign(sign).to_bits(),
                value.abs().to_bits(),
                (-value).to_bits(),
            ];
            assert_eq!(scalar, expected, "scalar {b:04x}");
            assert_eq!(
                [copied[i], magnitude[i], negated[i]],
                expected,
                "SIMD {b:04x}"
            );
        }
    }
}

// Seventeen lanes exercise a padded vector and a partially used mask byte.
fn odd_lanes(word: u128) -> (u64, i16) {
    let data = Simd::<i16, 17>::from_array(std::array::from_fn(|i| {
        word.rotate_right(7 * i as u32) as i16
    }));
    let mask = data.simd_lt(Simd::splat(0));
    let bits = mask.to_bitmask();
    assert_eq!(Mask::from_bitmask(black_box(bits)), mask);
    let idx = data.cast::<usize>() % Simd::splat(17);
    let gathered = Simd::<i16, 17>::gather_or(data.as_array(), idx, data);
    (bits, mask.select(gathered, data).reduce_sum())
}

// Compare ordinary StdFloat calls on odd-sized vectors. Normalize the NaN
// encoding and preserve all other bits, including the sign of zero.
fn simd_math() {
    use std::io::{BufWriter, Write};
    use std::simd::StdFloat;
    let mut out = BufWriter::new(std::io::stdout().lock());
    macro_rules! exercise {
        ($ty:ty, $lanes:literal, $bits:expr) => {{
            let bits = Simd::from_array(std::array::from_fn($bits));
            let x = black_box(Simd::<$ty, $lanes>::from_bits(bits));
            let base = black_box(Simd::splat(2.125));
            for row in [
                x.sin(),
                x.cos(),
                x.exp(),
                x.exp2(),
                x.ln(),
                x.log(base),
                x.log2(),
                x.log10(),
                x.sqrt(),
                x.round_ties_even(),
                x.round(),
                x.floor(),
                x.ceil(),
                x.trunc(),
                x.fract(),
            ] {
                for v in row.to_array() {
                    let bits = if v.is_nan() {
                        <$ty>::NAN.to_bits()
                    } else {
                        v.to_bits()
                    };
                    out.write_all(&bits.to_le_bytes()).unwrap();
                }
            }
        }};
    }
    // All binary16 encodings, with four repeated values to complete the final vector.
    for i in (0..65536).step_by(5) {
        exercise!(f16, 5, |j| (i + j) as u16);
    }
    for i in (0..8193).step_by(3) {
        exercise!(f32, 3, |j| ((i + j) as u32).wrapping_mul(0x9e3779b9));
        exercise!(f64, 3, |j| ((i + j) as u64)
            .wrapping_mul(0x9e3779b97f4a7c15));
    }
    out.flush().unwrap();
}

// Five lanes force a partial final vector. The second operand permutes
// all half-precision bit patterns, including infinities and signaling NaNs.
fn half_ops() {
    use std::io::{BufWriter, Write};

    let mut out = BufWriter::new(std::io::stdout().lock());
    for group in 0..13_108u32 {
        let bits = black_box(std::array::from_fn::<_, 5, _>(|k| {
            (group * 5 + k as u32) as u16
        }));
        let a = Simd::<f16, 5>::from_bits(Simd::from_array(bits));
        let b = Simd::<f16, 5>::from_bits(Simd::from_array(
            bits.map(|x| x.wrapping_mul(3191).rotate_left(3)),
        ));
        // Keep the sign of zero, and normalize only NaN payloads.
        let mut put = |x: f16| {
            let value = if x.is_nan() { 0x7e00 } else { x.to_bits() };
            out.write_all(&value.to_le_bytes()).unwrap();
        };
        for v in [
            a + b,
            a - b,
            a * b,
            a / b,
            a % b,
            a.simd_min(b),
            a.simd_max(b),
        ] {
            for x in v.to_array() {
                put(x);
            }
        }
        for x in [
            a.reduce_sum(),
            a.reduce_product(),
            a.reduce_min(),
            a.reduce_max(),
        ] {
            put(x);
        }
        macro_rules! casts {
            ($($ty:ty),*) => {
                $(for x in a.cast::<$ty>().to_array() {
                    out.write_all(&x.to_le_bytes()).unwrap();
                })*
            };
        }
        casts!(u8, i8, u16, i16, u32, i32, u64, i64);
    }
    out.flush().unwrap();
}

// Decode the truncated magnitude without floating-point casts. An infinite
// value or a finite value above u128::MAX saturates. NaNs convert to zero.
fn magnitude(bits: u128, exponent_bits: u32, fraction: u32) -> u128 {
    let mask = (1u128 << exponent_bits) - 1;
    let exponent = (bits >> fraction) & mask;
    let significand = bits & ((1 << fraction) - 1);
    let bias = mask / 2;
    if exponent < bias || (exponent == mask && significand != 0) {
        return 0;
    }
    let n = (exponent - bias) as u32;
    if exponent == mask || n >= 128 {
        return u128::MAX;
    }
    let raw = significand | (1 << fraction);
    if n < fraction {
        raw >> (fraction - n)
    } else {
        raw << (n - fraction)
    }
}

fn saturation() {
    macro_rules! convert {
        ($x:expr, $ty:ty, $expected:expr, $fits:expr) => {{
            let expected = $expected as $ty;
            assert_eq!(black_box($x as $ty), expected);
            assert_eq!(black_box($x.to_int_saturating::<$ty>()), expected);
            let checked = $fits.then_some(expected);
            assert_eq!(
                $x.to_int_checked::<$ty>(),
                checked,
                "bits {:x}",
                $x.to_bits()
            );
            if checked.is_some() {
                assert_eq!($x.to_int_strict::<$ty>(), expected);
            }
        }};
    }
    macro_rules! check {
        ($ty:ty, $exp:expr, $fraction:expr) => {{
            let sign = 1u128 << ($exp + $fraction);
            let inf = sign - (1u128 << $fraction);
            let bias = (1u128 << ($exp - 1)) - 1;
            let mut samples = Vec::new();
            if $exp == 5 {
                // Cover every binary16 encoding, including NaN payloads.
                samples.extend(0..sign);
            } else {
                samples.extend([0, 1, inf - 1, inf, inf + 1, sign - 1]);
                // Probe powers of two and three neighboring floats on each side.
                for n in 0..=128u128 {
                    let b = (n + bias) << $fraction;
                    if b >= inf {
                        break;
                    }
                    samples.extend(b - 3..=b + 3);
                }
            }
            for bits in samples {
                for raw in [bits, bits | sign] {
                    let x = black_box(<$ty>::from_bits(raw as _));
                    let abs = magnitude(raw, $exp, $fraction);
                    let unsigned = if raw & sign != 0 { 0 } else { abs };
                    let signed = if raw & sign == 0 {
                        abs.min(i128::MAX as u128) as i128
                    } else if abs > i128::MAX as u128 {
                        i128::MIN
                    } else {
                        -(abs as i128)
                    };
                    let negative = raw & sign != 0;
                    // No input has 128 significant bits. This sentinel
                    // always indicates overflow, even for u128.
                    let valid = bits < inf && abs != u128::MAX;
                    macro_rules! pair {
                        ($s:ty, $u:ty) => {{
                            let lower = <$s>::MIN as i128;
                            let upper = <$s>::MAX as i128;
                            let limit = upper as u128 + u128::from(negative);
                            convert!(x, $s, signed.clamp(lower, upper), valid && abs <= limit);
                            let limit = <$u>::MAX as u128;
                            let fits = valid && (!negative || abs == 0) && abs <= limit;
                            convert!(x, $u, unsigned.min(limit), fits);
                        }};
                    }
                    pair!(i8, u8);
                    pair!(i16, u16);
                    pair!(i32, u32);
                    pair!(i64, u64);
                    pair!(i128, u128);
                    pair!(isize, usize);
                }
            }
        }};
    }
    check!(f16, 5, 10);
    check!(f32, 8, 23);
    check!(f64, 11, 52);
    check!(f128, 15, 112);
}

// Convert an integer magnitude directly to the target float encoding.
// Round once to nearest, with ties to an even low bit. A carry from
// the significand increments the exponent, possibly reaching infinity.
fn rounded(value: u128, exp: u32, frac: u32) -> u128 {
    if value == 0 {
        return 0;
    }
    let top = value.ilog2();
    let bias = (1u128 << (exp - 1)) - 1;
    let infinity = ((1u128 << exp) - 1) << frac;
    if u128::from(top) > bias {
        return infinity;
    }
    let significand = if top <= frac {
        value << (frac - top)
    } else {
        let drop = top - frac;
        let high = value >> drop;
        let low = value - (high << drop);
        let half = 1u128 << (drop - 1);
        high + u128::from(low > half || (low == half && high & 1 != 0))
    };
    ((bias + u128::from(top) - 1) << frac) + significand
}

fn integer_rounding() {
    macro_rules! check {
        ($ty:ty, $exp:expr, $frac:expr) => {{
            let mut values = vec![0, 1, u128::MAX];
            for top in 0..128 {
                let base = 1u128 << top;
                values.extend([base - 1, base, base + 1]);
                if top > $frac {
                    let gap = base >> $frac;
                    // Even and odd lower endpoints, then an exponent carry.
                    for lo in [base, base + gap, base + (base - gap)] {
                        let mid = lo + gap / 2;
                        values.extend([mid - 1, mid, mid.saturating_add(1)]);
                    }
                }
            }
            for n in values {
                let expect = rounded(n, $exp, $frac);
                macro_rules! pair {
                    ($u:ty, $i:ty) => {
                        if n <= <$u>::MAX as u128 {
                            let x = black_box(n as $u);
                            assert_eq!((x as $ty).to_bits() as u128, expect, "unsigned {n}");
                        }
                        if n <= <$i>::MAX as u128 {
                            let x = black_box(n as $i);
                            assert_eq!((x as $ty).to_bits() as u128, expect, "signed {n}");
                        }
                        if n > 0 && n <= <$i>::MAX as u128 + 1 {
                            let x = black_box((n as $i).wrapping_neg());
                            let negative = expect | (1u128 << ($exp + $frac));
                            assert_eq!((x as $ty).to_bits() as u128, negative, "signed -{n}");
                        }
                    };
                }
                pair!(u8, i8);
                pair!(u16, i16);
                pair!(u32, i32);
                pair!(u64, i64);
                pair!(u128, i128);
            }
        }};
    }
    check!(f16, 5, 10);
    check!(f32, 8, 23);
    check!(f64, 11, 52);
    check!(f128, 15, 112);
}

// Exercise 3-lane casts around adjacent representable integers.
// The odd lane count also tests the final partial SIMD register.
fn vector_rounding() {
    macro_rules! check {
        ($ty:ty, $exp:expr, $frac:expr) => {{
            let sign = 1u128 << ($exp + $frac);
            for top in 0..64 {
                let base = 1u64 << top;
                let gap = (base >> $frac).max(1);
                for lo in [base, base + gap, base + (base - gap)] {
                    let mid = lo + gap / 2;
                    let raw = black_box([mid - 1, mid, mid.saturating_add(1)]);
                    macro_rules! pair {
                        ($u:ty, $i:ty) => {{
                            let u = raw.map(|n| n as $u);
                            let floats = Simd::from_array(u).cast::<$ty>().to_array();
                            for (n, f) in u.into_iter().zip(floats) {
                                let bits = rounded(n as u128, $exp, $frac);
                                assert_eq!(f.to_bits() as u128, bits, "unsigned {n}");
                            }
                            let signed = raw.map(|n| (n as $i).wrapping_neg());
                            let floats = Simd::from_array(signed).cast::<$ty>().to_array();
                            for (n, f) in signed.into_iter().zip(floats) {
                                let bits = rounded(n.unsigned_abs() as u128, $exp, $frac);
                                let expected = if n < 0 { bits | sign } else { bits };
                                assert_eq!(f.to_bits() as u128, expected, "signed {n}");
                            }
                        }};
                    }
                    pair!(u32, i32);
                    pair!(u64, i64);
                }
            }
        }};
    }
    check!(f16, 5, 10);
    check!(f32, 8, 23);
    check!(f64, 11, 52);
}

// Monotone keys for IEEE totalOrder. Negative encodings run in
// descending order, including their quiet/signaling bit and payload.
fn ordering() {
    use std::cmp::Ordering::{Equal, Greater, Less};

    macro_rules! probe {
        ($ty:ty, $word:ty, $count:expr) => {{
            let sign = (1 as $word) << (<$word>::BITS - 1);
            let infinity = <$ty>::INFINITY.to_bits();
            let key = |bits: $word| if bits & sign == 0 { bits | sign } else { !bits };
            let check = |a: $word, b: $word| {
                let x = black_box(<$ty>::from_bits(a));
                let y = black_box(<$ty>::from_bits(b));
                let total = key(a).cmp(&key(b));
                let order = if a & !sign > infinity || b & !sign > infinity {
                    None
                } else if (a | b) & !sign == 0 {
                    Some(Equal)
                } else {
                    Some(total)
                };
                assert_eq!(x.total_cmp(&y), total);
                assert_eq!(x.partial_cmp(&y), order);
                assert_eq!(x == y, order == Some(Equal));
                assert_eq!(x != y, order != Some(Equal));
                assert_eq!(x < y, order == Some(Less));
                assert_eq!(x > y, order == Some(Greater));
                assert_eq!(x <= y, matches!(order, Some(Less | Equal)));
                assert_eq!(x >= y, matches!(order, Some(Greater | Equal)));
            };
            let range = [
                0,
                1,
                <$ty>::MIN_POSITIVE.to_bits() - 1,
                <$ty>::MIN_POSITIVE.to_bits(),
                infinity - 1,
                infinity,
                infinity + 1,
                <$ty>::NAN.to_bits(),
                sign - 1,
            ];
            for a in range {
                for b in range {
                    check(a, b);
                    check(a | sign, b);
                    check(a, b | sign);
                    check(a | sign, b | sign);
                }
            }
            // The low 16 bits repeat only after all binary16 inputs.
            let mut bits = 1u128;
            for _ in 0..$count {
                let a = bits as $word;
                bits = bits
                    .wrapping_mul(0xda942042e4dd58b5_5851f42d4c957f2d)
                    .wrapping_add(1);
                check(a, a);
                check(a, a ^ sign);
                check(a, a.wrapping_add(1));
                check(a, bits as $word);
            }
        }};
    }
    probe!(f16, u16, 65536);
    probe!(f32, u32, 4096);
    probe!(f64, u64, 4096);
    probe!(f128, u128, 4096);
}

fn main() {
    match std::env::args().nth(1).as_deref() {
        Some("bits") => return sign_bits(),
        Some("half") => return half_ops(),
        Some("math") => return simd_math(),
        _ => {}
    }
    saturation();
    integer_rounding();
    vector_rounding();
    ordering();
    binary16();
    narrowing();
    let mut word = 1u128;
    for i in 0..1024 {
        word = black_box(
            word.wrapping_mul(0xda942042e4dd58b5_5851f42d4c957f2d)
                .wrapping_add(1),
        );
        let p = 1u128 << (i % 128);
        let offset = ((i / 128) % 4) as u64;
        let sign = ((i / 512) as u64) << 63;
        let f = f64::from_bits(((p as f64).to_bits() | sign) + offset - 2);
        let v = black_box(Simd::from_array([f, f64::from_bits(word as u64)]));
        let a = Simd::from_array([word as i64, (word >> 64) as i64]);
        let b = Simd::from_array([p as i64, !(p as i64)]);
        let shifts = a & Simd::splat(63);
        let combined = (a.saturating_add(b) << shifts) ^ (a.saturating_sub(b) >> shifts);
        let q = black_box(f128::from_bits(word));
        println!(
            "{i} {:?} {:?} {:?} {:?} {:?} {} {} {} {} {:?}",
            v.cast::<i8>(),
            v.cast::<u32>(),
            v.cast::<i64>(),
            v.cast::<u64>(),
            combined,
            q as i128,
            q as u128,
            (word as i128 as f128).to_bits(),
            (word as f128).to_bits(),
            odd_lanes(word),
        );
    }
}
