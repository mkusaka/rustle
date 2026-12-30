"""Read Rust variadic vectors and homogeneous records with GNU C."""
import argparse
from itertools import product
import os
from pathlib import Path
import subprocess
import tempfile

C = """
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
typedef struct { __fp16 x, y; } HalfPair;
_Static_assert(sizeof(long double) == 16, "AAPCS64 binary128 required");
"""
RUST = """
#![feature(f16, f128, portable_simd)]
use std::ffi::VaList;
use std::hint::black_box;
use std::simd::Simd;
#[derive(Copy, Clone)]
#[repr(C)] struct Record<T, const N: usize>([T; N]);
#[derive(Copy, Clone)]
#[repr(C, packed)] struct Packed<T, const N: usize>([T; N]);
#[derive(Copy, Clone)]
#[repr(C)] struct Pair<A, B>(A, B);
#[derive(Copy, Clone)]
#[repr(transparent)] struct Half(f16);
macro_rules! aligned {
    ($name:ident, $align:literal) => {
        #[derive(Copy, Clone)]
        #[repr(C, align($align))] struct $name<T, const N: usize>([T; N]);
    }
}
aligned!(Aligned4, 4);
aligned!(Aligned8, 8);
aligned!(Aligned16, 16);
aligned!(Aligned32, 32);
aligned!(Aligned64, 64);
"""


def shapes():
    lanes = [(f"{sign}{bits}", f"{prefix}int{bits}_t", bits)
             for sign, prefix in (("u", "u"), ("i", "")) for bits in (8, 16, 32, 64)]
    lanes.extend([("f16", "__fp16", 16), ("f32", "float", 32), ("f64", "double", 64)])
    for element, ctype, bits in lanes:
        for width in (64, 128):
            key = f"v{width}_{element}"
            typedef = f"typedef {ctype} {key}_t __attribute__((vector_size({width // 8})));"
            lane = "-((i+1) as i32)" if element.startswith("i") else "(i+1)"
            value = (f"Simd::<{element}, {width // bits}>::from_array("
                     f"std::array::from_fn(|i| {lane} as {element}))")
            # v7 and the first stack slot exercise all lane types.
            prefix = range(3, 10) if element in ("u8", "u32", "f32") else (7, 8)
            yield key, typedef, value, prefix
    for n in (1, 2, 3, 4):
        key = f"quad{n}"
        typedef = f"typedef struct {{ long double fields[{n}]; }} {key}_t;"
        value = f"Record::<f128, {n}>(std::array::from_fn(|i| f128::from_bits(1.0f128.to_bits() + i as u128)))"
        yield key, typedef, value, range(3, 10)
        key = f"half{n}"
        typedef = f"typedef struct {{ __fp16 fields[{n}]; }} {key}_t;"
        value = f"Record::<f16, {n}>(std::array::from_fn(|i| f16::from_bits(0x3c00 + i as u16)))"
        yield key, typedef, value, range(3, 10)


def vector_records():
    for width, n in product((64, 128), (1, 2, 3, 4)):
        key = f"vec{width}x{n}"
        typedef = f"""
typedef uint32_t {key}_lane __attribute__((vector_size({width // 8})));
typedef struct {{ {key}_lane fields[{n}]; }} {key}_t;
"""
        value = (f"Record::<Simd<u32, {width // 32}>, {n}>(std::array::from_fn(|i| "
                 "Simd::from_array(std::array::from_fn(|j| (i * 10 + j + 1) as u32))))")
        yield key, typedef, value, range(3, 10)


def nested_records():
    # Keep a binary16 leaf count of two to four across different
    # combinations of C structs, transparent wrappers and arrays.
    for key, fields, value in (
        ("outer", "HalfPair a;", "Record([Pair(1.0f16, 2.0f16)])"),
        ("triple", "HalfPair a; __fp16 b;", "Pair(Pair(1.0f16, 2.0f16), 3.0f16)"),
        ("both", "HalfPair a, b;", "Pair(Pair(1.0f16, 2.0f16), Pair(3.0f16, 4.0f16))"),
        ("pairs", "HalfPair a[2];", "Record([Pair(1.0f16, 2.0f16), Pair(3.0f16, 4.0f16)])"),
        ("rows", "__fp16 a[2][2];", "Record([[1.0f16, 2.0f16], [3.0f16, 4.0f16]])"),
        ("combo", "__fp16 a[2], b[1];", "Pair([1.0f16, 2.0f16], [3.0f16])"),
        ("wrapped", "__fp16 a[3];", "Record([Half(1.0), Half(2.0), Half(3.0)])"),
    ):
        yield key, f"typedef struct {{ {fields} }} {key}_t;", value, (3, 7, 8, 9)


def packed_records():
    # An odd number of spilled arguments distinguishes eight-byte
    # stack slots from the alignment needed for wider members.
    for n in (1, 2, 3, 4):
        key = f"packed_half{n}"
        typedef = f"typedef struct __attribute__((packed)) {{ __fp16 fields[{n}]; }} {key}_t;"
        value = f"Packed::<f16, {n}>(std::array::from_fn(|i| (i + 1) as f16))"
        yield key, typedef, value, (3, 7, 8, 9)
        key = f"vec_packed64x{n}"
        typedef = f"""
typedef uint32_t {key}_lane __attribute__((vector_size(8)));
typedef struct __attribute__((packed)) {{ {key}_lane fields[{n}]; }} {key}_t;
"""
        value = (f"Packed::<Simd<u32, 2>, {n}>(std::array::from_fn(|i| "
                 "Simd::from_array(std::array::from_fn(|j| (i * 10 + j + 1) as u32))))")
        yield key, typedef, value, (3, 7, 8, 9)


def aligned_records():
    # Explicit alignment, no padding. The first integer spill leaves
    # an odd stack slot when gp == 6.
    fields = {
        ("f16", "__fp16"): ((2, 4), (4, 4), (4, 8)),
        ("f32", "float"): ((4, 16),),
        ("f64", "double"): ((2, 16), (4, 16), (4, 32)),
        ("f128", "long double"): ((2, 32), (4, 32), (4, 64)),
    }
    for (element, ctype), layouts in fields.items():
        for n, align in layouts:
            key = f"align{align}_{element}x{n}"
            typedef = f"typedef struct __attribute__((aligned({align}))) {{ {ctype} fields[{n}]; }} {key}_t;"
            value = f"Aligned{align}::<{element}, {n}>(std::array::from_fn(|i| (i+1) as {element}))"
            yield key, typedef, value, range(3, 10) if align == 16 else (3, 7, 8)
    for width, n, align in ((64, 2, 16), (64, 4, 16), (64, 4, 32),
                            (128, 2, 32), (128, 4, 32), (128, 4, 64)):
        key = f"vec_align{align}_{width}x{n}"
        typedef = f"""
typedef uint32_t {key}_lane __attribute__((vector_size({width // 8})));
typedef struct __attribute__((aligned({align}))) {{ {key}_lane fields[{n}]; }} {key}_t;
"""
        value = (f"Aligned{align}::<Simd<u32, {width // 32}>, {n}>(std::array::from_fn(|i| "
                 "Simd::from_array(std::array::from_fn(|j| (i * 10 + j + 1) as u32))))")
        yield key, typedef, value, range(3, 10) if align == 16 else (3, 7, 8)


def fixture():
    c, records = [C], [C]
    rust = [RUST, "fn main() {"]
    count = forwarded = 0
    for key, typedef, value, prefix in (*shapes(), *vector_records(), *aligned_records(), *packed_records(),
                                       *nested_records()):
        receiver = records if key.startswith("vec") else c
        receiver.append(f"""
{typedef}
int read_{key}(unsigned gp, unsigned fp, const void *expected, va_list ap) {{
    int status = 0;
    for (unsigned i=0; i<gp; i++) if (va_arg(ap, uint64_t) != 71) status |= 1;
    for (unsigned i=0; i<fp; i++) if (va_arg(ap, double) != 1.5) status |= 2;
    {key}_t v = va_arg(ap, {key}_t);
    if (memcmp(&v, expected, sizeof(v)) != 0) status |= 4;
    if (va_arg(ap, double) != -3.25) status |= 8;
    if (va_arg(ap, uint64_t) != 12345) status |= 16;
    return status;
}}
int check_{key}(unsigned gp, unsigned fp, const void *expected, ...) {{
    va_list ap;
    va_start(ap, expected);
    int status = read_{key}(gp, fp, expected, ap);
    va_end(ap);
    return status;
}}
""")
        rust.append(f"""
    unsafe extern "C" {{ fn check_{key}(gp:u32, fp:u32, expected:*const (), ...) -> i32; }}
""")
        # The shared GNU aggregate fixture exercises half records.
        forward = not key.startswith("half")
        if forward:
            rust.append(f"""
    unsafe extern "C" {{
        fn read_{key}(gp:u32, fp:u32, expected:*const (), ap: VaList<'_>) -> i32;
    }}
    // VaArgSafe excludes vectors and records. Let C consume each list.
    #[inline(never)]
    unsafe extern "C" fn forward_{key}(gp:u32, fp:u32, expected:*const (), ap: ...) -> i32 {{
        unsafe {{
            let first = read_{key}(gp, fp, expected, ap.clone());
            first | read_{key}(gp, fp, expected, ap)
        }}
    }}
""")
        rust.append(f"""
    let value = black_box({value});
    let expected = (&raw const value).cast::<()>();
""")
        # The three named arguments consume x0..x2. Force both banks to
        # spill independently, including an odd stack word before a quad.
        for gp, fp in product((4, 6), prefix):
            args = ", ".join(["71u64"] * gp + ["1.5f64"] * fp + ["value", "-3.25f64", "12345u64"])
            rust.append(f'    assert_eq!(unsafe {{ check_{key}({gp}, {fp}, expected, {args}) }}, '
                        f'0, "{key} gp{gp} fp{fp}");')
            count += 1
            # Check both a register-resident record and a forced spill.
            if forward and (gp, fp) in ((4, prefix[0]), (6, 8)):
                rust.append(f'    assert_eq!(unsafe {{ forward_{key}({gp}, {fp}, expected, {args}) }}, '
                            f'0, "forward {key} gp{gp} fp{fp}");')
                forwarded += 1
    return "\n".join(c), "\n".join(records), "\n".join(rust + ["}"]), count, forwarded


def main(compiler, plugin, target):
    musl = target.endswith("-musl")
    native = "host: aarch64-unknown-linux-gnu" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "aarch64-linux-gnu-gcc"
    prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-L", prefix]
    if musl:
        runner = [] if native else ["qemu-aarch64"]
    flags = ["-Clink-self-contained=yes"] if musl else []
    c, records, rust, count, forwarded = fixture()
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=180, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "receiver.c").write_text(c)
        Path(tmp, "caller.rs").write_text(rust)
        Path(tmp, "records.c").write_text(records)
        # Exercise GCC's stack protector even on hosts that default it off.
        # Both objects must precede rustc's libc selection so their guard
        # references resolve on GNU and self-contained musl links.
        subprocess.run([gcc, "-fstack-protector-strong", "-O2", "-c", "receiver.c", "-o", "receiver.o"], check=True, **opts)
        # GCC 14.2 can drop live HVA fields at -O2 even with a C
        # caller. Use its default optimization level only for these.
        subprocess.run([gcc, "-fstack-protector-strong", "-c", "records.c", "-o", "records.o"], check=True, **opts)
        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            for opt in (0, 3):
                subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                *flags, "--edition=2024", "-Ccodegen-units=1", f"-Copt-level={opt}", f"-Clinker={gcc}",
                                "-Clink-arg=-fuse-ld=bfd", "-Zpre-link-arg=receiver.o", "-Zpre-link-arg=records.o",
                                "caller.rs", "-o", "check"],
                               check=True, **opts)
                if musl and b"INTERP" in subprocess.check_output(["readelf", "-lW", "check"], **opts):
                    raise SystemExit("expected a statically linked musl executable")
                subprocess.run([*runner, "./check"], check=True, **opts)
                print(f"{target} {label} O{opt}: {count} direct and {forwarded} forwarded GNU C va_arg checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl"),
                        default="aarch64-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)
