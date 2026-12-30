"""Check freestanding scalar and SIMD rounding and half-precision Rust intrinsics."""
import argparse
import math
from pathlib import Path
import runpy
import struct

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_Q0, UC_ARM64_REG_Q1,
                                UC_ARM64_REG_Q2, UC_ARM64_REG_SP)

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
HALF = ("sqrt", "fabs", "trunc", "ceil", "floor", "round_ties_even", "fma", "fmuladd")
FORMATS = {16: ("<e", 10), 32: ("<f", 23), 64: ("<d", 52)}


def fixture():
    src = ["#![feature(intrinsics, f16, link_llvm_intrinsics, repr_simd, simd_ffi)]",
           mixed["SOURCE"].decode(), """
#[rustc_intrinsic] unsafe fn simd_round<T>(x:T)->T;
#[rustc_intrinsic] unsafe fn simd_round_ties_even<T>(x:T)->T;
#[rustc_intrinsic] fn round<T>(x:T)->T;
"""]
    for w in FORMATS:
        src.append(f"""
#[repr(simd)] pub struct V{w}([f{w}; {128//w}]);
unsafe extern "llvm-intrinsic" {{ #[link_name="llvm.round.f{w}"] fn rnd{w}(x:f{w})->f{w}; }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{w}(h:f{w})->f{w} {{ unsafe{{rnd{w}(h)}} }}
#[unsafe(no_mangle)] pub extern "C" fn send_rust{w}(h:f{w})->f{w} {{ round(h) }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_vec{w}(h:V{w})->V{w} {{ unsafe{{simd_round(h)}} }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_even{w}(h:V{w})->V{w} {{ unsafe{{simd_round_ties_even(h)}} }}
""")
    for op in HALF:
        extra = ", y:T, z:T" if op in ("fma", "fmuladd") else ""
        values = ", y, z" if extra else ""
        params = ", y:f16, z:f16" if extra else ""
        src.append(f"""
#[rustc_intrinsic] fn {op}<T>(x:T{extra})->T;
#[unsafe(no_mangle)] pub extern "C" fn send_{op}(h:f16{params})->f16 {{ {op}(h{values}) }}
""")
    return "\n".join(src).encode()


def encode(fmt, value):
    return int.from_bytes(struct.pack(fmt, value), "little")


def edges(w):
    fmt, fraction = FORMATS[w]
    inf = encode(fmt, math.inf)
    raw = [0, 1, (1 << fraction) - 1, 1 << fraction, inf - 1, inf, inf + 1, inf + (1 << (fraction - 1))]
    for value in (0.5, 1, 1.5, 2.5, 3.5, 17.5, 511.5, 2 ** fraction, 2 ** (fraction + 1)):
        raw.extend(encode(fmt, value) + step for step in (-1, 0, 1))
    return [r | (sign << (w - 1)) for sign in (0, 1) for r in raw]


def reference(w, op, raw):
    fmt, fraction = FORMATS[w]
    x, = struct.unpack(fmt, raw.to_bytes(w // 8, "little"))
    if op == "fabs":
        return raw & ((1 << (w - 1)) - 1)
    if math.isnan(x):
        return raw | (1 << (fraction - 1))
    if op == "sqrt":
        return encode(fmt, math.sqrt(x) if x >= 0 else math.nan)
    if not math.isfinite(x):
        return raw
    if op in ("fma", "fmuladd"):
        # The exact expression for every finite half fits binary64.
        value = x * 1.5 + 0.5
        return encode(fmt, value if abs(value) < 65520 else math.copysign(math.inf, value))
    if op == "round":
        n, d = abs(x).as_integer_ratio()
        value = (2 * n + d) // (2 * d)
    else:
        value = {"trunc": math.trunc, "floor": math.floor, "ceil": math.ceil, "round_ties_even": round}[op](x)
    return encode(fmt, math.copysign(value, x))


def execute(code, name, w, op, lanes, exhaustive):
    start, end, sp = 0x10000, 0x20000, 0x30000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(start, sp - start)
    cpu.mem_write(start, code["send_" + name])
    cpu.reg_write(UC_ARM64_REG_SP, sp)
    cpu.reg_write(UC_ARM64_REG_LR, end)
    # Pass both FMA operands in registers to avoid literal pool relocations.
    cpu.reg_write(UC_ARM64_REG_Q1, encode("<e", 1.5))
    cpu.reg_write(UC_ARM64_REG_Q2, encode("<e", 0.5))
    initial = cpu.context_save()
    samples = list(range(1 << 16)) if exhaustive and w == 16 else edges(w)
    count = 0
    for i in range(0, len(samples), lanes):
        values = samples[i:i+lanes]
        values.extend(samples[:lanes - len(values)])
        cpu.context_restore(initial)
        cpu.reg_write(UC_ARM64_REG_Q0, sum(v << (w * k) for k, v in enumerate(values)))
        cpu.emu_start(start, end, count=1024)
        if cpu.reg_read(UC_ARM64_REG_PC) != end or cpu.reg_read(UC_ARM64_REG_SP) != sp:
            raise AssertionError(f"invalid return from {name}")
        results = cpu.reg_read(UC_ARM64_REG_Q0)
        for k, v in enumerate(values):
            expected = reference(w, op, v)
            actual = (results >> (w * k)) & ((1 << w) - 1)
            if op == "fmuladd" and expected != actual:
                # Unlike fma, fmuladd permits an independently rounded product.
                x, = struct.unpack("<e", v.to_bytes(2, "little"))
                if math.isfinite(x):
                    product = x * 1.5
                    if abs(product) < 65520:
                        product, = struct.unpack("<e", struct.pack("<e", product))
                        expected = encode("<e", product + 0.5)
                    else:
                        expected = encode("<e", math.copysign(math.inf, product))
            if expected != actual:
                raise AssertionError((name, hex(v), hex(expected), hex(actual)))
            count += 1
    return count


def main(compiler, plugin, exhaustive=False):
    for target in ("aarch64-unknown-none", "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl",
                   "aarch64-apple-darwin", "aarch64-pc-windows-msvc"):
        for level in (0, 3):
            code = mixed["compile_code"](compiler, target, plugin, fixture(), f"-Copt-level={level}",
                                          "-Ctarget-feature=-fp16")
            full = exhaustive and target == "aarch64-unknown-none" and level == 3
            count = sum(execute(code, op, 16, op, 1, full) for op in HALF)
            for w in FORMATS:
                count += execute(code, str(w), w, "round", 1, full)
                count += execute(code, f"rust{w}", w, "round", 1, full)
                count += execute(code, f"vec{w}", w, "round", 128 // w, full)
                count += execute(code, f"even{w}", w, "round_ties_even", 128 // w, full)
            print(f"{target} O{level}: {count} scalar and SIMD results passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--exhaustive", action="store_true",
                        help="also sweep every half input for the bare-metal O3 code")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.exhaustive)
