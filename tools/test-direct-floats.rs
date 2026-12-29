//! Direct float operations must preserve signed zeros and NaN sign bits.
#![feature(f16, f128, link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]

use std::hint::black_box;
use std::mem::transmute;

macro_rules! declarations {
    ($ty:ty, $suffix:literal) => {
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.fabs.", $suffix)]
            fn fabs(x: $ty) -> $ty;
            #[link_name = concat!("llvm.canonicalize.", $suffix)]
            fn canonicalize(x: $ty) -> $ty;
            #[link_name = concat!("llvm.copysign.", $suffix)]
            fn copy(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.minimum.", $suffix)]
            fn minimum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.maximum.", $suffix)]
            fn maximum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.minnum.", $suffix)]
            fn minnum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.maxnum.", $suffix)]
            fn maxnum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.minimumnum.", $suffix)]
            fn minimumnum(x: $ty, y: $ty) -> $ty;
            #[link_name = concat!("llvm.maximumnum.", $suffix)]
            fn maximumnum(x: $ty, y: $ty) -> $ty;
        }
    };
}

macro_rules! rounding {
    ($ty:ty, $suffix:literal, $x:expr) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.floor.", $suffix)]
            fn floor(x: $ty) -> $ty;
            #[link_name = concat!("llvm.ceil.", $suffix)]
            fn ceil(x: $ty) -> $ty;
            #[link_name = concat!("llvm.trunc.", $suffix)]
            fn trunc(x: $ty) -> $ty;
            #[link_name = concat!("llvm.round.", $suffix)]
            fn round(x: $ty) -> $ty;
            #[link_name = concat!("llvm.roundeven.", $suffix)]
            fn even(x: $ty) -> $ty;
            #[link_name = concat!("llvm.rint.", $suffix)]
            fn rint(x: $ty) -> $ty;
            #[link_name = concat!("llvm.nearbyint.", $suffix)]
            fn nearby(x: $ty) -> $ty;
        }
        let x = $x;
        unsafe {
            [
                floor(x),
                ceil(x),
                trunc(x),
                round(x),
                even(x),
                rint(x),
                nearby(x),
            ]
        }
    }};
}

macro_rules! fused_and_root {
    ($ty:ty, $suffix:literal, $x:expr, $y:expr, $z:expr, $radicand:expr) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.fma.", $suffix)]
            fn fused(x: $ty, y: $ty, z: $ty) -> $ty;
            #[link_name = concat!("llvm.fmuladd.", $suffix)]
            fn contract(x: $ty, y: $ty, z: $ty) -> $ty;
            #[link_name = concat!("llvm.sqrt.", $suffix)]
            fn root(x: $ty) -> $ty;
        }
        unsafe { (fused($x, $y, $z), contract($x, $y, $z), root($radicand)) }
    }};
}

macro_rules! check_width {
    ($ty:ty, $scalar:literal, $n:literal, $vector:literal, $tiny_root:literal) => {{
        type F = $ty;
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct V([F; $n]);

        fn verify(x: F, y: F, results: [F; 9]) {
            let [abs, canonical, signed, low, high, lo, hi, lo_num, hi_num] = results;
            let sign = (-0.0 as F).to_bits();
            let magnitude = x.to_bits() & !sign;
            assert_eq!(abs.to_bits(), magnitude);
            let quiet = F::MIN_POSITIVE.to_bits() >> 1;
            let expected = if magnitude > F::INFINITY.to_bits() {
                x.to_bits() | quiet
            } else {
                x.to_bits()
            };
            assert_eq!(canonical.to_bits(), expected);
            assert_eq!(signed.to_bits(), magnitude | (y.to_bits() & sign));

            if x.is_nan() || y.is_nan() {
                assert!(low.is_nan() && high.is_nan());
                for v in [lo, hi, lo_num, hi_num] {
                    if x.is_nan() && y.is_nan() {
                        assert!(v.is_nan());
                    } else {
                        // Rustle picks the numeric result even for sNaN.
                        let number = if x.is_nan() { y } else { x };
                        assert_eq!(v.to_bits(), number.to_bits());
                    }
                }
            } else {
                let (small, large) = if x == y {
                    // Opposite zeros are equal in Rust comparisons.
                    (x.to_bits() | y.to_bits(), x.to_bits() & y.to_bits())
                } else if x < y {
                    (x.to_bits(), y.to_bits())
                } else {
                    (y.to_bits(), x.to_bits())
                };
                for v in [low, lo, lo_num] {
                    assert_eq!(v.to_bits(), small);
                }
                for v in [high, hi, hi_num] {
                    assert_eq!(v.to_bits(), large);
                }
            }
        }

        fn scalar(x: F, y: F) {
            declarations!(F, $scalar);
            unsafe {
                let out = [
                    fabs(x),
                    canonicalize(x),
                    copy(x, y),
                    minimum(x, y),
                    maximum(x, y),
                    minnum(x, y),
                    maxnum(x, y),
                    minimumnum(x, y),
                    maximumnum(x, y),
                ];
                verify(x, y, out);
            }
        }

        fn vector(x: [F; $n], y: [F; $n]) {
            declarations!(V, $vector);
            let (a, b) = (V(x), V(y));
            unsafe {
                let out = [
                    fabs(a),
                    canonicalize(a),
                    copy(a, b),
                    minimum(a, b),
                    maximum(a, b),
                    minnum(a, b),
                    maxnum(a, b),
                    minimumnum(a, b),
                    maximumnum(a, b),
                ]
                .map(|v| transmute::<V, [F; $n]>(v));
                for i in 0..$n {
                    verify(x[i], y[i], out.map(|lanes| lanes[i]));
                }
            }
        }

        fn check_rounding(row: [F; 6], results: [F; 7]) {
            let [x, floor, ceil, trunc, away, even] = row;
            // The process uses the default nearest-even rounding mode.
            let expected = [floor, ceil, trunc, away, even, even, even];
            for (got, want) in results.into_iter().zip(expected) {
                if x.is_nan() {
                    assert!(got.is_nan());
                } else {
                    assert_eq!(got.to_bits(), want.to_bits());
                }
            }
        }

        let tiny = F::from_bits(1);
        // The first three products distinguish fused evaluation from a
        // rounded product, double rounding, and intermediate overflow.
        let eps = F::EPSILON;
        let cases: [[F; 4]; 9] = black_box([
            [1.0 + eps, 1.0 - eps, -1.0, -(eps * eps)],
            [1.5, 1.0 + eps, -tiny, 1.5 + eps],
            [F::MAX, 2.0, F::MIN, F::MAX],
            [-0.0, 2.0, -0.0, -0.0],
            [-0.0, 2.0, 0.0, 0.0],
            [tiny, 1.0, tiny, tiny + tiny],
            [F::INFINITY, 0.0, 1.0, F::NAN],
            [F::NEG_INFINITY, 1.0, F::INFINITY, F::NAN],
            [1.0, 2.0, F::NAN, F::NAN],
        ]);
        let roots: [[F; 2]; 9] = black_box([
            [-0.0, -0.0],
            [0.0, 0.0],
            [0.25, 0.5],
            [9.0, 3.0],
            [tiny, F::from_bits($tiny_root)],
            [F::INFINITY, F::INFINITY],
            [F::NEG_INFINITY, F::NAN],
            [-1.0, F::NAN],
            [F::NAN, F::NAN],
        ]);
        fn check_result(got: F, expected: F) {
            if expected.is_nan() {
                assert!(got.is_nan());
            } else {
                assert_eq!(got.to_bits(), expected.to_bits());
            }
        }
        for i in 0..cases.len() {
            let [x, y, z, expected] = cases[i];
            let (result, contracted, root) = fused_and_root!(F, $scalar, x, y, z, roots[i][0]);
            check_result(result, expected);
            check_result(contracted, expected);
            check_result(root, roots[i][1]);

            let index = |k: usize| (i + k) % cases.len();
            let inputs = |j: usize| V(std::array::from_fn(|k| cases[index(k)][j]));
            let radicands = V(std::array::from_fn(|k| roots[index(k)][0]));
            let (products, contracted, square_roots) =
                fused_and_root!(V, $vector, inputs(0), inputs(1), inputs(2), radicands);
            let products = unsafe { transmute::<V, [F; $n]>(products) };
            let contracted = unsafe { transmute::<V, [F; $n]>(contracted) };
            let square_roots = unsafe { transmute::<V, [F; $n]>(square_roots) };
            for k in 0..$n {
                check_result(products[k], cases[index(k)][3]);
                check_result(contracted[k], cases[index(k)][3]);
                check_result(square_roots[k], roots[index(k)][1]);
            }
        }

        let rows: [[F; 6]; 18] = black_box([
            // Input, floor, ceil, trunc, halfway away, halfway even.
            [0.0; 6],
            [-0.0; 6],
            [tiny, 0.0, 1.0, 0.0, 0.0, 0.0],
            [-tiny, -1.0, -0.0, -0.0, -0.0, -0.0],
            [0.5, 0.0, 1.0, 0.0, 1.0, 0.0],
            [-0.5, -1.0, -0.0, -0.0, -1.0, -0.0],
            [1.5, 1.0, 2.0, 1.0, 2.0, 2.0],
            [-1.5, -2.0, -1.0, -1.0, -2.0, -2.0],
            [2.5, 2.0, 3.0, 2.0, 3.0, 2.0],
            [-2.5, -3.0, -2.0, -2.0, -3.0, -2.0],
            [2.75, 2.0, 3.0, 2.0, 3.0, 3.0],
            [-2.25, -3.0, -2.0, -2.0, -2.0, -2.0],
            [F::MAX; 6],
            [F::MIN; 6],
            [F::INFINITY; 6],
            [F::NEG_INFINITY; 6],
            [F::NAN; 6],
            [F::from_bits(F::NEG_INFINITY.to_bits() | 3); 6],
        ]);
        for (i, &row) in rows.iter().enumerate() {
            check_rounding(row, rounding!(F, $scalar, row[0]));
            let batch = std::array::from_fn::<_, $n, _>(|k| rows[(i + k) % rows.len()]);
            let x = V(batch.map(|lane| lane[0]));
            let results = rounding!(V, $vector, x).map(|v| unsafe { transmute::<V, [F; $n]>(v) });
            for k in 0..$n {
                check_rounding(batch[k], results.map(|v| v[k]));
            }
        }

        let values: [F; 10] = black_box([
            -0.0,
            0.0,
            3.5,
            -6.0,
            F::from_bits(1),
            F::INFINITY,
            F::NEG_INFINITY,
            F::from_bits(F::NAN.to_bits() | 7),
            F::from_bits(F::INFINITY.to_bits() | 3),
            F::from_bits(F::NEG_INFINITY.to_bits() | 5),
        ]);
        for i in 0..values.len() {
            for j in 0..values.len() {
                scalar(values[i], values[j]);
                vector(
                    std::array::from_fn(|k| values[(i + k) % values.len()]),
                    std::array::from_fn(|k| values[(j + 3 * k) % values.len()]),
                );
            }
        }
    }};
}

macro_rules! check_math {
    ($ty:ty, $scalar:literal, $n:literal, $vector:literal, $op:literal, $method:ident) => {{
        type F = $ty;
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct V([F; $n]);

        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.", $op, ".", $scalar)]
            fn scalar(x: F) -> F;
            #[link_name = concat!("llvm.", $op, ".", $vector)]
            fn vector(x: V) -> V;
        }

        let cases: [F; 16] = black_box([
            -0.0, 0.0, -1.0, 1.0, 0.25, -0.75, 2.0, 10.0,
            F::from_bits(1), F::MIN_POSITIVE, F::MAX, F::MIN,
            F::INFINITY, F::NEG_INFINITY, F::NAN, 3.125,
        ]);
        for batch in cases.chunks_exact($n) {
            let lanes: [F; $n] = batch.try_into().unwrap();
            let results = unsafe { transmute::<V, [F; $n]>(vector(V(lanes))) };
            for (x, lane) in lanes.into_iter().zip(results) {
                let expected = x.$method();
                for got in [unsafe { scalar(x) }, lane] {
                    if expected.is_nan() {
                        assert!(got.is_nan(), "{}({x})", $op);
                    } else {
                        assert_eq!(got.to_bits(), expected.to_bits(), "{}({x})", $op);
                    }
                }
            }
        }
    }};
}

macro_rules! check_math_widths {
    ($op:literal, $method:ident) => {{
        check_math!(f32, "f32", 4, "v4f32", $op, $method);
        check_math!(f64, "f64", 2, "v2f64", $op, $method);
    }};
}

macro_rules! check_pow {
    ($ty:ty, $scalar:literal, $vector:literal) => {{
        type F = $ty;
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct V([F; 2]);

        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.pow.", $scalar)]
            fn pow(x: F, y: F) -> F;
            #[link_name = concat!("llvm.pow.", $vector)]
            fn powers(x: V, y: V) -> V;
            #[link_name = concat!("llvm.atan2.", $scalar)]
            fn angle(y: F, x: F) -> F;
            #[link_name = concat!("llvm.atan2.", $vector)]
            fn angles(y: V, x: V) -> V;
            #[link_name = concat!("llvm.exp10.", $scalar)]
            fn exp10(x: F) -> F;
            #[link_name = concat!("llvm.exp10.", $vector)]
            fn exp10s(x: V) -> V;
        }

        let lanes = |v| unsafe { transmute::<V, [F; 2]>(v) };
        unsafe {
            let x: [F; 2] = black_box([9.0, -2.0]);
            let y: [F; 2] = black_box([0.5, -3.0]);
            let expected = [x[0].powf(y[0]), x[1].powf(y[1])];
            assert_eq!(lanes(powers(V(x), V(y))), expected);
            assert_eq!(pow(x[0], y[0]), expected[0]);
            assert!(pow(x[1], y[0]).is_nan());
            for y in [y, black_box([-0.0, 0.0])] {
                let result = lanes(angles(V(y), V(x)));
                for i in 0..2 {
                    let expected = y[i].atan2(x[i]).to_bits();
                    assert_eq!(result[i].to_bits(), expected);
                    assert_eq!(angle(y[i], x[i]).to_bits(), expected);
                }
            }
            assert_eq!(exp10(black_box(0.0)), 1.0);
            assert_eq!(lanes(exp10s(V(black_box([F::NEG_INFINITY, F::INFINITY])))), [0.0, F::INFINITY]);
        }
    }};
}

macro_rules! check_exponents {
    ($ty:ty, $scalar:literal, $vector:literal, $min_exp:literal) => {{
        type F = $ty;
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct V([F; 2]);
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct I([i32; 2]);

        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.powi.", $scalar, ".i32")]
            fn powi(x: F, n: i32) -> F;
            #[link_name = concat!("llvm.powi.", $vector, ".i32")]
            fn powis(x: V, n: i32) -> V;
            #[link_name = concat!("llvm.ldexp.", $scalar, ".i32")]
            fn ldexp(x: F, n: i32) -> F;
            #[link_name = concat!("llvm.ldexp.", $vector, ".v2i32")]
            fn scale(x: V, n: I) -> V;
        }

        let lanes = |v| unsafe { transmute::<V, [F; 2]>(v) };
        unsafe {
            for n in black_box([16_777_217, -16_777_217, i32::MAX, i32::MIN, 0]) {
                let sign: F = if n & 1 == 0 { 1.0 } else { -1.0 };
                assert_eq!(powi(black_box(-1.0), n), sign);
                assert_eq!(lanes(powis(black_box(V([-1.0, 1.0])), n)), [sign, 1.0]);
            }
            assert_eq!(powi(black_box(-2.0), -3), -0.125);
            assert_eq!(powi(black_box(-0.0), 3).to_bits(), (-0.0 as F).to_bits());

            // The low bit of this binary128 significand would disappear
            // if either side of the compiler-builtins call used binary64.
            let next = F::from_bits((1.0 as F).to_bits() + 1);
            let bases = black_box([next, -next]);
            for n in black_box([1, 2, 3, -1, -2]) {
                let expected = bases.map(|x| x.powi(n).to_bits());
                assert_eq!(lanes(powis(V(bases), n)).map(F::to_bits), expected);
                assert_eq!(powi(bases[0], n).to_bits(), expected[0]);
            }

            let tiny = F::from_bits(1);
            for (x, n, expected) in black_box([
                ([next, -next], [0, 0], [next, -next]),
                ([1.5, -2.0], [2, -3], [6.0, -0.25]),
                ([1.0, -1.0], [$min_exp, $min_exp - 1], [tiny, -0.0]),
                ([F::MAX, -0.0], [i32::MAX, i32::MIN], [F::INFINITY, -0.0]),
            ]) {
                let result = lanes(scale(V(x), I(n)));
                for i in 0..2 {
                    assert_eq!(result[i].to_bits(), expected[i].to_bits());
                    assert_eq!(ldexp(x[i], n[i]).to_bits(), expected[i].to_bits());
                }
            }
        }
    }};
}

macro_rules! check_fpclass {
    ($float:ty, $suffix:literal, $mask:ty) => {{
        type F = $float;
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.is.fpclass.", $suffix)]
            fn classify(x: F, mask: $mask) -> bool;
        }
        let inf = F::INFINITY.to_bits();
        let sign = F::NEG_INFINITY.to_bits() ^ inf;
        let normal = F::MIN_POSITIVE.to_bits();
        let quiet = normal >> 1;
        for (bits, class) in [
            (inf | 1, 0), (sign | inf | (quiet - 1), 0),
            (inf | quiet, 1), (sign | inf | quiet | 1, 1),
            (sign | inf, 2), (sign | (inf - 1), 3), (sign | normal, 3),
            (sign | 1, 4), (sign | (normal - 1), 4),
            (sign, 5), (0, 6),
            (1, 7), (normal - 1, 7), (normal, 8), (inf - 1, 8), (inf, 9),
        ] {
            let x = F::from_bits(black_box(bits));
            // Every mask must be an immediate, including in debug builds.
            unsafe {
                let flags = [
                    classify(x, 1), classify(x, 2), classify(x, 4), classify(x, 8),
                    classify(x, 16), classify(x, 32), classify(x, 64), classify(x, 128),
                    classify(x, 256), classify(x, 512),
                ];
                assert_eq!(flags, std::array::from_fn::<_, 10, _>(|i| i == class));
                assert!(!classify(x, 0));
                assert!(classify(x, 0x3ff));
                assert_eq!(classify(x, 0x060), matches!(class, 5 | 6));
                assert_eq!(classify(x, 0x1f8), (3..=8).contains(&class));
                assert_eq!(classify(x, 0x003), class < 2);
            }
        }
    }};
}

macro_rules! check_extended_math {
    ($ty:ty, $scalar:literal, $vector:literal, $tiny_exp:literal) => {{
        type F = $ty;
        #[repr(simd)]
        #[derive(Clone, Copy)]
        struct V([F; 2]);

        macro_rules! unary {
            ($op:literal, $x:expr, $expected:expr) => {{
                unsafe extern "llvm-intrinsic" {
                    #[link_name = concat!("llvm.", $op, ".", $scalar)]
                    fn scalar(x: F) -> F;
                    #[link_name = concat!("llvm.", $op, ".", $vector)]
                    fn vector(x: V) -> V;
                }
                let input: F = black_box($x);
                let expected: F = $expected;
                unsafe {
                    assert_eq!(scalar(input).to_bits(), expected.to_bits(), "{}", $op);
                    let v = transmute::<V, [F; 2]>(vector(V([input, F::NAN])));
                    assert_eq!(v[0].to_bits(), expected.to_bits(), "{}", $op);
                    assert!(v[1].is_nan(), "{}", $op);
                }
            }};
        }

        unary!("sin", -0.0, -0.0);
        unary!("cos", 0.0, 1.0);
        unary!("tan", -0.0, -0.0);
        unary!("asin", -0.0, -0.0);
        unary!("acos", 1.0, 0.0);
        unary!("atan", -0.0, -0.0);
        unary!("sinh", -0.0, -0.0);
        unary!("cosh", 0.0, 1.0);
        unary!("tanh", -0.0, -0.0);
        unary!("exp", 0.0, 1.0);
        unary!("exp10", 0.0, 1.0);
        unary!("log", 1.0, 0.0);
        unary!("log10", 1.0, 0.0);
        // Do not truncate quad inputs or results through f64.
        let tiny = F::from_bits(1);
        unary!("exp2", $tiny_exp, tiny);
        unary!("log2", tiny, $tiny_exp);
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.atan2.", $vector)]
            fn angle(y: V, x: V) -> V;
            #[link_name = concat!("llvm.pow.", $vector)]
            fn powers(x: V, y: V) -> V;
        }
        unsafe {
            let xy = angle(V(black_box([-0.0, 0.0])), V([1.0, 1.0]));
            let signs = transmute::<V, [F; 2]>(xy).map(F::to_bits);
            assert_eq!(signs, [(-0.0 as F).to_bits(), 0]);
            let z = powers(V(black_box([2.0, -2.0])), V([$tiny_exp, 3.0]));
            assert_eq!(transmute::<V, [F; 2]>(z), [tiny, -8.0]);
        }
    }};
}

macro_rules! check_half_storage {
    ($ty:ty, $suffix:literal) => {{
        unsafe extern "llvm-intrinsic" {
            #[link_name = concat!("llvm.convert.to.fp16.", $suffix)]
            fn pack(x: $ty) -> u16;
            #[link_name = concat!("llvm.convert.from.fp16.", $suffix)]
            fn unpack(bits: u16) -> $ty;
        }
        unsafe {
            for bits in 0..=u16::MAX {
                let expected = f16::from_bits(bits);
                let expanded = unpack(bits);
                if expected.is_nan() {
                    assert!(expanded.is_nan());
                    assert!(f16::from_bits(pack(expanded)).is_nan());
                } else {
                    assert_eq!(expanded.to_bits(), (expected as $ty).to_bits());
                    assert_eq!(pack(expanded), bits);
                }
            }
            // Every binary16 midpoint fits in binary32. For the last gap
            // use the next unbounded value, 65536, to test overflow at 65520.
            for lower in 0u16..=0x7bff {
                let a = f16::from_bits(lower) as f32;
                let b = if lower == 0x7bff {
                    65536.0
                } else {
                    f16::from_bits(lower + 1) as f32
                };
                let mid = black_box(((a + b) * 0.5) as $ty);
                // Work in the source width. Narrowing through an intermediate
                // float can erase the one-bit difference on either side.
                for (x, expected) in [
                    (mid.next_down(), lower),
                    (mid, lower + (lower & 1)),
                    (mid.next_up(), lower + 1),
                ] {
                    assert_eq!(pack(x), expected);
                    assert_eq!(pack(-x), expected | 0x8000);
                    assert_eq!((x as f16).to_bits(), expected);
                    assert_eq!((-x as f16).to_bits(), expected | 0x8000);
                }
            }
        }
    }};
}

fn check_errno() {
    unsafe extern "C" {
        fn __errno_location() -> *mut i32;
    }
    unsafe extern "llvm-intrinsic" {
        #[link_name = "llvm.acos.f64"]
        fn acos(x: f64) -> f64;
    }
    unsafe {
        let errno = __errno_location();
        let saved = *errno;
        *errno = 42;
        let value = acos(black_box(2.0));
        let observed = *errno;
        *errno = saved;
        assert!(value.is_nan());
        assert_eq!(observed, 42);
    }
}

fn main() {
    check_errno();
    check_half_storage!(f32, "f32");
    check_half_storage!(f64, "f64");
    check_half_storage!(f128, "f128");
    check_extended_math!(f16, "f16", "v2f16", -24.0);
    check_extended_math!(f128, "f128", "v2f128", -16494.0);
    check_fpclass!(f16, "f16", i32);
    check_fpclass!(f32, "f32", u32);
    check_fpclass!(f64, "f64", i32);
    check_fpclass!(f128, "f128", u32);
    check_pow!(f32, "f32", "v2f32");
    check_pow!(f64, "f64", "v2f64");
    check_exponents!(f16, "f16", "v2f16", -24);
    check_exponents!(f32, "f32", "v2f32", -149);
    check_exponents!(f64, "f64", "v2f64", -1074);
    check_exponents!(f128, "f128", "v2f128", -16494);
    check_math_widths!("asin", asin);
    check_math_widths!("acos", acos);
    check_math_widths!("atan", atan);
    check_math_widths!("tan", tan);
    check_math_widths!("sinh", sinh);
    check_math_widths!("cosh", cosh);
    check_math_widths!("tanh", tanh);
    check_math_widths!("sin", sin);
    check_math_widths!("cos", cos);
    check_math_widths!("exp", exp);
    check_math_widths!("exp2", exp2);
    check_math_widths!("log", ln);
    check_math_widths!("log2", log2);
    check_math_widths!("log10", log10);

    // Last argument is the nearest square root of the least positive
    // subnormal. Its exponent is even except for binary32 (-149).
    check_width!(f16, "f16", 8, "v8f16", 0x0c00);
    check_width!(f32, "f32", 4, "v4f32", 0x1a35_04f3);
    check_width!(f64, "f64", 2, "v2f64", 0x1e60_0000_0000_0000);
    check_width!(f128, "f128", 2, "v2f128", 0x1fc8_0000_0000_0000_0000_0000_0000_0000);
}
