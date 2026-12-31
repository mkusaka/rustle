"""Run bare-metal ARM64 and RV64 scalar arithmetic with soft-float runtime helpers."""
from fractions import Fraction
import math
import operator
import os
import random
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0].decode()


def casts(arm):
    source, asm, count = "", "", 0
    rng = random.Random(164)
    mask = (1 << 64) - 1

    def probe(src, dst, cases, op="cast", expr=None):
        nonlocal source, asm, count
        name = f"{op}_{src}_{dst}"
        expr = expr or f"x as {dst}"
        source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn {name}(x: {src}) -> {dst} {{ {expr} }}
"""
        wide = int(dst[1:]) == 128
        shift = 0 if wide else 64 - int(dst[1:])
        asm += ".pushsection .rodata\n.balign 8\n" + name + "_data:\n"
        compact = src == dst == "f16"
        rows = []
        for x, expected in cases:
            if compact:
                rows.append(f"    .short {x}, {expected}\n")
            else:
                rows.append(f"    .quad {x & mask}, {(x >> 64) & mask}, "
                            f"{(expected << shift) & mask}, {(expected >> 64) & mask}\n")
            count += 1
        asm += "".join(rows)
        asm += name + "_end:\n.popsection\n"
        if compact and arm:
            asm += f"""
    ldr x19, ={name}_data
    ldr x20, ={name}_end
1:
    ldrh w0, [x19]
    bl {name}
    and w0, w0, #65535
    ldrh w9, [x19, #2]
    cmp w0, w9
    b.ne .Lfail
    add x19, x19, #4
    cmp x19, x20
    b.ne 1b
"""
        elif compact:
            asm += f"""
    lla s0, {name}_data
    lla s1, {name}_end
1:
    lhu a0, 0(s0)
    call {name}
    slli a0, a0, 48
    srli a0, a0, 48
    lhu t0, 2(s0)
    bne a0, t0, .Lfail
    addi s0, s0, 4
    bne s0, s1, 1b
"""
        elif arm:
            high = "cmp x1, x10; b.ne .Lfail" if wide else ""
            asm += f"""
    ldr x19, ={name}_data
    ldr x20, ={name}_end
1:
    ldp x0, x1, [x19]
    bl {name}
    lsl x0, x0, #{shift}
    ldp x9, x10, [x19, #16]
    cmp x0, x9
    b.ne .Lfail
    {high}
    add x19, x19, #32
    cmp x19, x20
    b.ne 1b
"""
        else:
            high = "ld t1, 24(s0); bne a1, t1, .Lfail" if wide else ""
            asm += f"""
    lla s0, {name}_data
    lla s1, {name}_end
1:
    ld a0, 0(s0)
    ld a1, 8(s0)
    call {name}
    slli a0, a0, {shift}
    ld t0, 16(s0)
    bne a0, t0, .Lfail
    {high}
    addi s0, s0, 32
    bne s0, s1, 1b
"""

    def bits(x, width):
        fmt = {16: "<e", 32: "<f", 64: "<d"}[width]
        try:
            return int.from_bytes(struct.pack(fmt, float(x)), "little")
        except OverflowError:
            return bits(math.copysign(math.inf, x), width)

    # Round integer inputs directly to the destination precision. Going
    # through a Python double first could round a 64-bit integer twice.
    def rounded(x, width):
        shift = max(0, abs(x).bit_length() - {16: 11, 32: 24, 64: 53, 128: 113}[width])
        q, r = divmod(abs(x), 1 << shift)
        twice = 2 * r
        if twice > 1 << shift or (twice == 1 << shift and q & 1):
            q += 1
        if width == 128:
            if q == 0:
                return 0
            power = q.bit_length() - 1
            fraction = (q - (1 << power)) << (112 - power) if power <= 112 else 0
            return (int(x < 0) << 127) | ((power + shift + 16383) << 112) | fraction
        return bits((-q if x < 0 else q) << shift, width)

    for width, fmt in ((16, "<e"), (32, "<f"), (64, "<d")):
        values = {rng.getrandbits(width) for _ in range(128)}
        for x in (0.0, -0.0, 0.75, -0.75, 1.5, -1.5, math.inf, -math.inf, math.nan):
            values.add(bits(x, width))
        for exp in (7, 8, 15, 16, 31, 32, 63, 64, 86, 87, 88, 115, 116, 117, 127, 128):
            for sign in (-1, 1):
                for offset in (-1, 0, 1):
                    values.add(bits(sign << exp, width) + offset)
        floats = [(raw, struct.unpack(fmt, raw.to_bytes(width // 8, "little"))[0]) for raw in sorted(values)]
        for other in (16, 32, 64):
            if other != width:
                probe(f"f{width}", f"f{other}", [(raw, bits(x, other)) for raw, x in floats if not math.isnan(x)])
        for n in (8, 16, 32, 64, 128):
            for signed in (False, True):
                lo = -(1 << (n - 1)) if signed else 0
                hi = (1 << (n - int(signed))) - 1
                name = ("i" if signed else "u") + str(n)
                # Clamp infinities before truncation. Rust maps NaN to zero.
                expected = [(raw, 0 if math.isnan(x) else int(min(hi, max(lo, x)))) for raw, x in floats]
                probe(f"f{width}", name, expected)
                ints = [lo, lo + 1, hi - 1, hi, 0, 1, *[rng.randint(lo, hi) for _ in range(64)]]
                if n == 64 and not signed:
                    ints += [(1 << 63) + (1 << 39) + k for k in (-1, 0, 1)]
                probe(name, f"f{width}", [(x, rounded(x, width)) for x in ints])
    quad_rng = random.Random(128)
    quad_sign = 1 << 127
    quad_inf = 32767 << 112
    values = {0, 1, (1 << 112) - 1, quad_inf, quad_inf + 1, quad_sign - 1}
    for exp in range(-1, 130):
        base = (exp + 16383) << 112
        values.update((base - 1, base, base + 1, base + quad_rng.getrandbits(112)))
    values.update([x | quad_sign for x in values])

    def trunc_quad(raw):
        mag = raw & (quad_sign - 1)
        if mag > quad_inf:
            return 0
        if mag >= 16511 << 112:
            n = 1 << 128
        else:
            significand = (1 << 112) | (mag & ((1 << 112) - 1))
            n = (significand << 16) >> (16511 - (mag >> 112))
        return -n if raw & quad_sign else n

    for n in (8, 16, 32, 64, 128):
        for signed in (False, True):
            lo = -(1 << (n - 1)) if signed else 0
            hi = (1 << (n - int(signed))) - 1
            name = ("i" if signed else "u") + str(n)
            expected = [(x, min(hi, max(lo, trunc_quad(x)))) for x in sorted(values)]
            probe("f128", name, expected)
            ints = [lo, lo + 1, hi - 1, hi, 0, 1, *[quad_rng.randint(lo, hi) for _ in range(64)]]
            probe(name, "f128", [(x, rounded(x, 128)) for x in ints])
    casts = count
    source += "#[rustc_intrinsic] fn fabs<T>(x: T) -> T;\n"
    for width, fraction in ((16, 10), (32, 23), (64, 52), (128, 112)):
        ty = f"f{width}"
        source += f"#[rustc_intrinsic] fn copysign{ty}(x: {ty}, y: {ty}) -> {ty};\n"
        sign = 1 << (width - 1)
        infinity = sign - (1 << fraction)
        # Include both quiet and signaling NaNs. Compare the full payload.
        values = [0, 1, infinity, infinity + 1, infinity + (1 << (fraction - 1)), sign - 1]
        values.extend(rng.getrandbits(width - 1) for _ in range(128))
        values += [x | sign for x in values]
        positive = [(x, x & (sign - 1)) for x in values]
        negative = [(x, x | sign) for x in values]
        probe(ty, ty, positive, "abs", "fabs(x)")
        probe(ty, ty, positive, "plus", f"copysign{ty}(x, 0.0)")
        probe(ty, ty, negative, "minus", f"copysign{ty}(x, -0.0)")
    signs = count - casts
    modes = {"floor": math.floor, "ceil": math.ceil, "trunc": math.trunc,
             "round": lambda x: math.floor(abs(x)) + (abs(x) - math.floor(abs(x)) >= 0.5),
             "round_ties_even": round}
    for op in modes:
        source += f"#[rustc_intrinsic] fn {op}<T>(x: T) -> T;\n"
    for width, fmt in ((16, "<e"), (32, "<f"), (64, "<d")):
        ty = f"f{width}"
        if width == 16 and os.environ.get("RUSTLE_SOFTFLOAT_ALL_HALF") == "1":
            values = range(1 << 16)
        else:
            values = {rng.getrandbits(width) for _ in range(512)}
            for x in (0.0, -0.0, math.inf, -math.inf):
                values.add(bits(x, width))
            for n in range(-8, 8):
                for offset in (-1, 0, 1):
                    values.add(bits(n + 0.5, width) + offset)
        floats = [(raw, struct.unpack(fmt, raw.to_bytes(width // 8, "little"))[0]) for raw in sorted(values)]
        for op, function in modes.items():
            # NaN payloads after rounding are unspecified. Retain the sign
            # of zero explicitly because Python's integer results lose it.
            pairs = [(raw, bits(math.copysign(function(x), x), width) if math.isfinite(x) else raw)
                     for raw, x in floats if not math.isnan(x)]
            probe(ty, ty, pairs, op, f"{op}(x)")

    # Decode binary128 as exact rationals. Include half-way values and
    # immediate neighbours on either side of the 64-bit word boundary.
    values = {0, 1, (1 << 112) - 1, 32767 << 112}
    for exponent in range(-2, 114):
        base = (16383 + exponent) << 112
        values.update((base - 1, base, base + 1, base + rng.getrandbits(112)))
        if 0 <= exponent < 112:
            half = 1 << (111 - exponent)
            for n in (1, 3):
                values.update(base + n * half + delta for delta in (-1, 0, 1))

    def rounded_quad(raw, op):
        sign, mag = raw & (1 << 127), raw & ((1 << 127) - 1)
        exp = mag >> 112
        if exp >= 16383 + 112:
            return raw
        significand = (mag & ((1 << 112) - 1)) + ((1 << 112) if exp else 0)
        x = Fraction(significand, 1 << (16383 + 112 - max(exp, 1)))
        integer = abs(modes[op](-x if sign else x))
        if not integer:
            return sign
        power = integer.bit_length() - 1
        fraction = (integer - (1 << power)) << (112 - power)
        return sign | ((16383 + power) << 112) | fraction

    values.update([x | (1 << 127) for x in values])
    for op in modes:
        cases = [(x, rounded_quad(x, op)) for x in sorted(values)]
        probe("f128", "f128", cases, op, f"{op}(x)")
    return source, asm, (casts, signs, count - casts - signs)


def quad_words(value):
    # The probe inputs are zero, non-finite or normal binary64 values.
    raw = int.from_bytes(struct.pack("<d", value), "little")
    exp = (raw >> 52) & 2047
    frac = raw & ((1 << 52) - 1)
    assert exp or not frac
    wide_exp = 32767 if exp == 2047 else (exp + 16383 - 1023 if exp else 0)
    bits = ((raw >> 63) << 127) | (wide_exp << 112) | (frac << 60)
    return bits & ((1 << 64) - 1), bits >> 64


def quad_call(arm, name, a, b, expected, boolean):
    args = [*quad_words(a), *quad_words(b)]
    result = [int(expected)] if boolean else quad_words(expected)
    if arm:
        data = "".join(f"    ldr x{i}, ={word}\n" for i, word in enumerate(args))
        data += f"    bl probe_{name}_f128\n"
        if boolean:
            data += "    and w0, w0, #255\n"
        for i, word in enumerate(result):
            data += f"    ldr x9, ={word}\n    cmp x{i}, x9\n    b.ne .Lfail\n"
    else:
        data = "".join(f"    li a{i}, {word}\n" for i, word in enumerate(args))
        data += f"    call probe_{name}_f128\n"
        if boolean:
            data += "    andi a0, a0, 255\n"
        for i, word in enumerate(result):
            data += f"    li t0, {word}\n    bne a{i}, t0, .Lfail\n"
    return data


def fixture(arm, with_math, with_transcendentals=True):
    source = "#![feature(f16, f128, intrinsics, link_llvm_intrinsics, auto_traits, repr_simd, simd_ffi)]\n" + BASE
    source += """
#[lang = "legacy_receiver"] pub trait LegacyReceiver {}
impl<T: PointeeSized> LegacyReceiver for &T {}
impl Copy for f128 {}
impl Copy for f16 {}
impl Copy for f32 {}
impl Copy for f64 {}
#[lang = "eq"] pub trait PartialEq<Rhs = Self> {
    fn eq(&self, rhs: &Rhs) -> bool;
    fn ne(&self, rhs: &Rhs) -> bool;
}
#[lang = "partial_ord"] pub trait PartialOrd<Rhs = Self> {
    fn lt(&self, rhs: &Rhs) -> bool;
    fn le(&self, rhs: &Rhs) -> bool;
    fn ge(&self, rhs: &Rhs) -> bool;
    fn gt(&self, rhs: &Rhs) -> bool;
}
"""
    assembly = ".text\n.globl _start\n_start:\n"
    for op in ("add", "sub", "mul", "div", "neg", "rem"):
        params = "" if op == "neg" else "<Rhs = Self>"
        args = "" if op == "neg" else ", rhs: Rhs"
        source += f'#[lang = "{op}"] pub trait {op.title()}{params} {{ type Output; fn {op}(self{args}) -> Self::Output; }}\n'
    if with_math and with_transcendentals:
        source += """
#[rustc_intrinsic] fn sin<T>(x: T) -> T;
#[rustc_intrinsic] fn cos<T>(x: T) -> T;
#[rustc_intrinsic] fn log<T>(x: T) -> T;
#[rustc_intrinsic] fn log2<T>(x: T) -> T;
#[rustc_intrinsic] fn log10<T>(x: T) -> T;
#[rustc_intrinsic] fn exp<T>(x: T) -> T;
#[rustc_intrinsic] fn exp2<T>(x: T) -> T;
#[rustc_intrinsic] fn powf<T>(x: T, y: T) -> T;
"""
    if with_math:
        source += """
#[rustc_intrinsic] fn sqrt<T>(x: T) -> T;
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang="destruct"] pub trait Destruct {}
#[rustc_intrinsic] pub const unsafe fn simd_extract<T, U>(x: T, idx: u32) -> U;
#[rustc_intrinsic] fn powi<T>(x: T, n: i32) -> T;
#[rustc_intrinsic] fn fma<T>(x: T, y: T, z: T) -> T;
#[rustc_intrinsic] fn fmuladd<T>(x: T, y: T, z: T) -> T;
"""
    for ty, fmt in (("f16", "e"), ("f32", "f"), ("f64", "d"), ("f128", None)):
        def bits(value):
            return int.from_bytes(struct.pack("<" + fmt, value), "little")
        def check(name, a, b, expected, boolean=False):
            nonlocal assembly
            if ty == "f128":
                assembly += quad_call(arm, name, a, b, expected, boolean)
                return
            shift = 0 if boolean else 64 - int(ty[1:])
            answer = int(expected) if boolean else bits(expected)
            if arm:
                assembly += f"""
    ldr x0, ={bits(a)}
    ldr x1, ={bits(b)}
    bl probe_{name}_{ty}
    lsl x0, x0, #{shift}
    ldr x9, ={answer << shift}
    cmp x0, x9
    b.ne .Lfail
"""
                return
            assembly += f"""
    li a0, {bits(a)}
    li a1, {bits(b)}
    call probe_{name}_{ty}
    slli a0, a0, {shift}
    li t0, {answer << shift}
    bne a0, t0, .Lfail
"""
        for name, op, answer in (("add", "+", 8.0), ("sub", "-", 4.0), ("mul", "*", 12.0),
                                 ("div", "/", 3.0), ("neg", "-", -6.0)):
            expr = "-x" if name == "neg" else f"x {op} y"
            args = "" if name == "neg" else ", y: Self"
            source += f"""
impl {name.title()} for {ty} {{
    type Output = Self;
    fn {name}(self{args}) -> Self {{ {expr.replace("x", "self")} }}
}}
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> {ty} {{ {expr} }}
"""
            check(name, 6.0, 2.0, answer)
            if name == "neg":
                check(name, 0.0, 0.0, -0.0)
                check(name, -0.0, 0.0, 0.0)
                check(name, float("nan"), 0.0, -float("nan"))
            if name == "div":
                check(name, -1.0, 0.0, -float("inf"))
            if name == "mul" and ty != "f128":
                tiny = 2.0 ** {"f16": -24, "f32": -149, "f64": -1074}[ty]
                check(name, tiny, 2.0, 2.0 * tiny)
        if with_math:
            source += f"""
impl Rem for {ty} {{
    type Output = Self;
    fn rem(self, y: Self) -> Self {{ self % y }}
}}
#[unsafe(no_mangle)]
pub extern "C" fn probe_rem_{ty}(x: {ty}, y: {ty}) -> {ty} {{ x % y }}
"""
            check("rem", -5.5, 2.0, -1.5)
            check("rem", -4.0, -2.0, -0.0)
            if ty != "f128" and with_transcendentals:
                for name, x, y, expected in (
                    ("sin", -0.0, 0.0, -0.0), ("cos", 0.0, 0.0, 1.0),
                    ("log", 1.0, 0.0, 0.0), ("log2", 0.125, 0.0, -3.0),
                    ("log10", 10.0, 0.0, 1.0), ("exp", -0.0, 0.0, 1.0),
                    ("exp2", 3.0, 0.0, 8.0), ("powf", -2.0, 3.0, -8.0),
                ):
                    expr = "powf(x, y)" if name == "powf" else f"{name}(x)"
                    source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> {ty} {{ {expr} }}
"""
                    check(name, x, y, expected)
            # Direct declarations use the intrinsic ABI. The wrapper's
            # external signature remains scalar, even for two-lane calls.
            source += f"#[repr(simd)] struct V{ty}([{ty}; 2]);\n"
            for op, arity, a, b, answer in (
                ("sqrt", 1, 2.25, 0.0, 1.5), ("floor", 1, -2.5, 0.0, -3.0),
                ("ceil", 1, -2.5, 0.0, -2.0), ("trunc", 1, -2.5, 0.0, -2.0),
                ("round", 1, -2.5, 0.0, -3.0), ("roundeven", 1, -2.5, 0.0, -2.0),
                ("minimum", 2, 0.0, -0.0, -0.0), ("maximum", 2, -0.0, 0.0, 0.0),
                ("minnum", 2, math.nan, 3.0, 3.0), ("maxnum", 2, 3.0, math.nan, 3.0),
                ("minimumnum", 2, 3.0, -2.0, -2.0), ("maximumnum", 2, 3.0, -2.0, 3.0),
                ("fma", 3, 6.0, 2.0, 13.0), ("fmuladd", 3, 6.0, 2.0, 13.0),
            ):
                for vector in (False, True):
                    suffix = ("v2" if vector else "") + ty
                    value = ("V" if vector else "") + ty
                    name = ("vector_" if vector else "scalar_") + op
                    params = ", ".join(f"{p}: {value}" for p in "xyz"[:arity])
                    operands = ["x", "y", "1.0"][:arity]
                    if vector:
                        operands = [f"{value}([0.0, {v}])" for v in operands]
                    expr = f"direct_{name}_{ty}({', '.join(operands)})"
                    if vector:
                        expr = f"simd_extract({expr}, 1)"
                    source += f"""
unsafe extern "llvm-intrinsic" {{
    #[link_name = "llvm.{op}.{suffix}"]
    fn direct_{name}_{ty}({params}) -> {value};
}}
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> {ty} {{ unsafe {{ {expr} }} }}
"""
                    check(name, a, b, answer)
            # Retain signed exponent bits in a freestanding no_core crate
            # without requiring Neg for i32.
            for suffix, x, n, expected in (
                ("reciprocal", -2.0, -3, -0.125), ("min", -1.0, -(1 << 31), 1.0),
                ("odd", -1.0, (1 << 24) + 1, -1.0), ("zero", -0.0, 3, -0.0),
            ):
                name = "powi_" + suffix
                source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> {ty} {{
    powi(x, {n & 0xffff_ffff}u32 as i32)
}}
"""
                check(name, x, 0.0, expected)
            for name in ("sqrt", "fma", "fmuladd"):
                expr = "sqrt(x)" if name == "sqrt" else f"{name}(x, y, -1.0)"
                source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> {ty} {{ {expr} }}
"""
                if name == "sqrt":
                    check(name, 2.25, 0.0, 1.5)
                    check(name, -0.0, 0.0, -0.0)
                    check(name, math.inf, 0.0, math.inf)
                else:
                    check(name, 6.0, 2.0, 11.0)
                    if name == "fma" and ty != "f128":
                        # The product alone rounds to one. Fusing retains the residual.
                        delta = 2.0 ** {"f16": -6, "f32": -13, "f64": -27}[ty]
                        check(name, 1.0 + delta, 1.0 - delta, -(delta * delta))
            for name in ("minimum", "maximum", "minimum_number_nsz_", "maximum_number_nsz_"):
                source += f"""
#[rustc_intrinsic] fn {name}{ty}(x: {ty}, y: {ty}) -> {ty};
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> {ty} {{ {name}{ty}(x, y) }}
"""
                minimum = name.startswith("min")
                check(name, 5.0, -2.0, -2.0 if minimum else 5.0)
                check(name, -2.0, 5.0, -2.0 if minimum else 5.0)
                if name.endswith("nsz_"):
                    check(name, math.nan, 1.0, 1.0)
                    check(name, 1.0, math.nan, 1.0)
                else:
                    check(name, -0.0, 0.0, -0.0 if minimum else 0.0)
                    check(name, 0.0, -0.0, -0.0 if minimum else 0.0)
        for trait, methods in (("PartialEq", (("eq", "=="), ("ne", "!="))),
                               ("PartialOrd", (("lt", "<"), ("le", "<="), ("gt", ">"), ("ge", ">=")))):
            source += f"impl {trait} for {ty} {{\n"
            for name, op in methods:
                source += f"fn {name}(&self, rhs: &Self) -> bool {{ *self {op} *rhs }}\n"
            source += "}\n"
            for name, op in methods:
                source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn probe_{name}_{ty}(x: {ty}, y: {ty}) -> bool {{ x {op} y }}
"""
                for a, b in ((3.0, 2.0), (2.0, 3.0), (0.0, -0.0),
                             (float("nan"), 1.0), (1.0, float("nan"))):
                    check(name, a, b, getattr(operator, name)(a, b), True)
    source += """
#[unsafe(no_mangle)]
pub extern "C" fn probe_constant_f128(_x: f128, _y: f128) -> f128 { 3.25 }
#[unsafe(no_mangle)]
pub extern "C" fn probe_roundtrip_f128(x: f128, _y: f128) -> f128 { (x as f64) as f128 }
"""
    assembly += quad_call(arm, "constant", 1.0, 2.0, 3.25, False)
    assembly += quad_call(arm, "roundtrip", -7.25, 2.0, -7.25, False)
    extra, operations, count = casts(arm)
    source += extra
    assembly += operations
    if arm:
        return source, count, assembly + """
    mov x0, #0
    b .Ldone
.Lfail:
    mov x0, #1
.Ldone:
    mov x8, #93
    svc #0
"""
    return source, count, assembly + """
    li a0, 0
    j .Ldone
.Lfail:
    li a0, 1
.Ldone:
    li a7, 93
    ecall
"""


def main(compiler, backend, target, runtime):
    arm = target in ("aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat")
    if not arm and target not in ("riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf",
                                   "riscv64imac-unknown-nuttx-elf"):
        raise SystemExit(f"unsupported test target: {target}")
    # The standalone RV64IM libgcc archive lacks the math entry points.
    with_math = Path(runtime).name != "libgcc.a"
    # NuttX expects the OS math library to provide sin, exp, pow and
    # related functions. Still exercise fmod, sqrt, fma and fmuladd.
    with_transcendentals = target != "riscv64imac-unknown-nuttx-elf"
    source, count, assembly = fixture(arm, with_math, with_transcendentals)
    if with_math and not with_transcendentals:
        all_source, _, all_asm = fixture(arm, with_math)
    prefix = "aarch64-linux-gnu-" if arm else "riscv64-linux-gnu-"
    assembler = [] if arm else ["-march=rv64im", "-mabi=lp64"]
    runner = ["qemu-aarch64"] if arm else ["qemu-riscv64", "-cpu", "sifive-e51"]
    if target.startswith("riscv64im-"):
        runner[-1] += ",a=false,c=false"
    with tempfile.TemporaryDirectory() as cwd:
        def run(*args, **kwargs):
            subprocess.run(args, cwd=cwd, check=True, timeout=120, text=True, **kwargs)

        run(prefix + "as", *assembler, "-o", "entry.o", "-", input=assembly)
        for level in (0, 3):
            compile_args = (compiler, "-Zcodegen-backend=" + backend, "--target="+target,
                            "--crate-name=math", "--crate-type=lib", "--emit=obj", "-Cpanic=abort",
                            f"-Copt-level={level}", "-Aunused-variables")
            if with_math and not with_transcendentals:
                # A relocatable link extracts the rebuilt library members
                # while retaining references to the missing OS symbols.
                run(prefix + "as", *assembler, "-o", "all-entry.o", "-", input=all_asm)
                run(*compile_args, "-o", "all.o", "-", input=all_source)
                run(prefix + "ld", "-r", "--gc-sections", "-e", "_start", "--no-relax",
                    "-o", "imports.o", "all-entry.o", "all.o", runtime)
                output = subprocess.check_output([prefix + "nm", "-u", "imports.o"],
                                                 cwd=cwd, text=True, timeout=60)
                imports = {line.split()[-1] for line in output.splitlines() if line.strip()}
                expected = {name + suffix for name in
                            ("sin", "cos", "log", "log2", "log10", "exp", "exp2", "pow")
                            for suffix in ("", "f")}
                if imports != expected:
                    raise SystemExit(f"{target} libm imports differ: {imports ^ expected}")
                print(f"{target} O{level} verified {len(expected)} NuttX libm imports "
                      "(transcendentals not executed)", flush=True)
            run(*compile_args, "-o", "math.o", "-", input=source)
            run(prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe", "entry.o", "math.o", runtime)
            run(*runner, "./probe")
            math_note = " and math intrinsics" if with_math else ""
            if with_math and not with_transcendentals:
                math_note = ", fmod, powi, sqrt, fma and fmuladd"
            print(f"{target} O{level} scalar arithmetic{math_note}, comparisons, "
                  f"{count[0]} casts, {count[1]} sign and {count[2]} rounding checks passed", flush=True)


if __name__ == "__main__":
    compiler, backend, target, runtime = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)), str(Path(backend).resolve(strict=True)),
         target, str(Path(runtime).resolve(strict=True)))
