"""Run bare-metal ARM64 and RV64 scalar arithmetic with soft-float runtime helpers."""
import math
import operator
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

    def probe(src, dst, cases):
        nonlocal source, asm, count
        name = f"cast_{src}_{dst}"
        source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn {name}(x: {src}) -> {dst} {{ x as {dst} }}
"""
        shift = 64 - int(dst[1:])
        asm += ".pushsection .rodata\n.balign 8\n" + name + "_data:\n"
        for x, expected in cases:
            asm += f"    .quad {x & mask}, {(expected << shift) & mask}\n"
            count += 1
        asm += name + "_end:\n.popsection\n"
        if arm:
            asm += f"""
    ldr x19, ={name}_data
    ldr x20, ={name}_end
1:
    ldr x0, [x19]
    bl {name}
    lsl x0, x0, #{shift}
    ldr x9, [x19, #8]
    cmp x0, x9
    b.ne .Lfail
    add x19, x19, #16
    cmp x19, x20
    b.ne 1b
"""
        else:
            asm += f"""
    lla s0, {name}_data
    lla s1, {name}_end
1:
    ld a0, 0(s0)
    call {name}
    slli a0, a0, {shift}
    ld t0, 8(s0)
    bne a0, t0, .Lfail
    addi s0, s0, 16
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
        shift = max(0, abs(x).bit_length() - {16: 11, 32: 24, 64: 53}[width])
        q, r = divmod(abs(x), 1 << shift)
        twice = 2 * r
        if twice > 1 << shift or (twice == 1 << shift and q & 1):
            q += 1
        return bits((-q if x < 0 else q) << shift, width)

    for width, fmt in ((16, "<e"), (32, "<f"), (64, "<d")):
        values = {rng.getrandbits(width) for _ in range(128)}
        for x in (0.0, -0.0, 0.75, -0.75, 1.5, -1.5, math.inf, -math.inf, math.nan):
            values.add(bits(x, width))
        for exp in (7, 8, 15, 16, 31, 32, 63, 64):
            for sign in (-1, 1):
                for offset in (-1, 0, 1):
                    values.add(bits(sign << exp, width) + offset)
        floats = [(raw, struct.unpack(fmt, raw.to_bytes(width // 8, "little"))[0]) for raw in sorted(values)]
        for other in (16, 32, 64):
            if other != width:
                probe(f"f{width}", f"f{other}", [(raw, bits(x, other)) for raw, x in floats if not math.isnan(x)])
        for n in (8, 16, 32, 64):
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
    return source, asm, count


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


def fixture(arm):
    source = "#![feature(f16, f128)]\n" + BASE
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
    for op in ("add", "sub", "mul", "div", "neg"):
        params = "" if op == "neg" else "<Rhs = Self>"
        args = "" if op == "neg" else ", rhs: Rhs"
        source += f'#[lang = "{op}"] pub trait {op.title()}{params} {{ type Output; fn {op}(self{args}) -> Self::Output; }}\n'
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
    if not arm and target not in ("riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf"):
        raise SystemExit(f"unsupported test target: {target}")
    source, count, assembly = fixture(arm)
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
            run(compiler, "-Zcodegen-backend=" + backend, "--target="+target,
                "--crate-name=math", "--crate-type=lib", "--emit=obj", "-Cpanic=abort",
                f"-Copt-level={level}", "-Aunused-variables", "-o", "math.o", "-", input=source)
            run(prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe", "entry.o", "math.o", runtime)
            run(*runner, "./probe")
            print(f"{target} O{level} scalar arithmetic, comparisons and {count} casts passed", flush=True)


if __name__ == "__main__":
    compiler, backend, target, runtime = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)), str(Path(backend).resolve(strict=True)),
         target, str(Path(runtime).resolve(strict=True)))
