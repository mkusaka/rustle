"""Cross-call AAPCS64 C variadic functions with named floating and vector aggregates."""
from itertools import product
import os
import tempfile
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
TAIL = 0x7ff8000034567890
EXTRA_ELF = ("aarch64-linux-android", "aarch64-unknown-freebsd", "aarch64-unknown-netbsd",
             "aarch64-unknown-openbsd", "aarch64-unknown-linux-ohos", "aarch64-unknown-none",
             "aarch64-kmc-solid_asp3", "aarch64-nintendo-switch-freestanding",
             "aarch64-oe-linux-gnu", "aarch64-unknown-helenos",
             "aarch64-unknown-illumos", "aarch64-unknown-l4re-uclibc",
             "aarch64-unknown-managarm-mlibc", "aarch64-unknown-nto-qnx700",
             "aarch64-unknown-nto-qnx710", "aarch64-unknown-nto-qnx710_iosock",
             "aarch64-unknown-qnx", "aarch64-unknown-redox",
             "aarch64-unknown-trusty", "aarch64-wrs-vxworks",
             "aarch64-unknown-fuchsia")


def fixture(kinds, windows=False, unnamed=False):
    src = ["#![feature(f16,f128,repr_simd,simd_ffi)]\n" + h["PRELUDE"] + """
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);
impl Copy for BFloat {}
impl Copy for f16 {}
impl Copy for f128 {}
#[repr(simd)] pub struct V64([u32; 2]);
#[repr(simd)] pub struct V128([u32; 4]);
impl Copy for V64 {}
impl Copy for V128 {}
"""]
    payloads = {"f16": 0x7e11, "BFloat": 0x7fc1,
                "f32": 0xffc12340, "f64": 0xfff8000012345000,
                "f128": 0x7fff800012345678fedcba9876543210,
                "V64": 0xdeadbeef01234567, "V128": 0x102030405060708090a0b0c0d0e0f101}
    cases = []
    layouts = [(n, ty, "", 0) for n, ty in product((1, 2, 3, 4), kinds)]
    # Unpadded over-aligned records keep their natural field widths.
    # Test ordinary calls too: a V64 record must not split at v7.
    for n, ty in ((4, "f32"), (2, "f64"), (4, "f64"), (2, "V64"), (4, "V64")):
        layouts.extend([(n, ty, "fixed", 16), (n, ty, "named", 16)])
    for ty in ("f16", "BFloat"):
        layouts.extend([(2, ty, "named", 4), (4, ty, "named", 4), (4, ty, "named", 8)])
    for ty in ("f128", "V128"):
        layouts.extend([(2, ty, "named", 32), (4, ty, "named", 32), (4, ty, "named", 64)])
    layouts.extend([(4, "f64", "named", 32), (4, "V64", "named", 32)])
    packed = ("f16", "BFloat", "f128", "V64", "V128")
    layouts.extend((n, ty, "named", 1) for n, ty in product((2, 3, 4), packed))
    if windows:
        layouts = [item for item in layouts if item[1] in kinds and item[2] != "fixed"]
        # A transparent one-lane vector must stay in a SIMD register
        # even when its machine type is the same as a scalar double.
        for elt in ("u64", "f64"):
            src.append(f"#[repr(simd)] pub struct V{elt}([{elt}; 1]); impl Copy for V{elt} {{}}")
            payloads[f"V{elt}"] = payloads["V64"]
        layouts.extend((1, ty, "transparent", 0) for ty in (*kinds, "Vu64", "Vf64"))
    if unnamed:
        layouts = [(n, ty, "", 0) for n, ty in product((1, 2, 3, 4), kinds)]
        layouts.extend((1, ty, "direct", 0) for ty in ("V64", "V128"))
        layouts.extend((2, ty, "named", 16) for ty in ("f64", "V64"))
        layouts.extend((2, ty, "named", 1) for ty in ("f16", "V64"))
    for n, ty, mode, alignment in layouts:
        tag = mode if alignment in (0, 16) else f"{mode}A{alignment}_"
        record = f"Record{tag}{n}{ty}"
        align = f", align({alignment})" if alignment else ""
        if alignment == 1:
            align = ", packed"
        suffix = "f64,u64" if mode == "fixed" else "..."
        names = "tail:f64,last:u64" if mode == "fixed" else "mut ap:..."
        load = "" if mode == "fixed" else """
    let tail:f64=unsafe{va_arg(&mut ap)};
    let last:u64=unsafe{va_arg(&mut ap)};"""
        decl = ",".join(f"x{i}:{ty}" for i in range(n))
        layout = "transparent" if mode == "transparent" else f"C{align}"
        src.append(f"#[repr({layout})] pub struct {record} {{ {decl} }}")
        base = payloads[ty]
        values = [base+i for i in range(n)] + [TAIL]
        # For additional alignments, force partial register availability
        # and a spill behind an odd-sized floating-point prefix.
        prefixes = product((7, 9), (5, 7, 8, 9)) if alignment in (0, 16) else ((9, 7), (7, 9))
        if windows:
            # A spill must follow all eight GPR slots. Test a partial
            # SIMD bank as well as an odd stack prefix before a Q slot.
            prefixes = ((0, 0), (7, 8 - n), (9, 8 - n)) if not alignment else ((7, 8 - n),)
            if mode != "transparent":
                prefixes += ((8, 8), (9, 8))
                if n > 1:
                    prefixes += ((8, 7), (9, 7))
        if unnamed:
            prefixes = ((1, 4), (7, 7), (9, 7), (9, 8))
        for gp, fp in prefixes:
            key = f"{tag}{ty}_{n}_{gp}_{fp}"
            # Windows passes a scalar double in the integer bank, so
            # use actual vectors to occupy its SIMD registers.
            double = ty.startswith("V") and not windows
            prefix = "f64" if double else ty
            fields = [f"g{i}:u64" for i in range(gp)] + [f"f{i}:{prefix}" for i in range(fp)]
            carrier = ty if mode == "direct" else record
            sig = ",".join(fields + [f"record:{carrier}"])
            # AAPCS64 allocates the unnamed record like a named one.
            # A typed receiver can inspect its members while va_arg
            # reads the following unnamed integer and double.
            sender = ",".join(fields) if unnamed else sig
            init = ",".join(f"x{i}:x{i}" for i in range(n))
            data = "x0" if mode == "direct" else f"{record}{{{init}}}"
            args = ",".join(["word"]*gp + (["0.0"] if double else ["x0"])*fp + [data, "tail", "last"])
            for result in sorted({ty,"u64","f64"}):
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{result}(
    sink:unsafe extern "C" fn({sender},{suffix})->{result},word:u64,last:u64,{decl},tail:f64
)->{result} {{unsafe{{sink({args})}}}}
""")
            reads = [(f"record.x{i}",ty,values[i]) for i in range(n)]
            if mode == "direct":
                reads = [("record", ty, values[0])]
            reads += [("tail","f64",TAIL), ("last","u64",mixed["FIRST"])]
            for i,(expr,result,expected) in enumerate(reads):
                recv = f"read_{key}_{i}"
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},{names})->{result}{{{load}
    {expr}
}}
""")
                register = {"BFloat": "f16", "V64": "f64", "V128": "f128",
                            "Vu64": "f64", "Vf64": "f64"}.get(result, result)
                cases.append((f"send_{key}_{result}", recv, values, register, expected))
    return "\n".join(src).encode(), cases


def check_unnamed(compiler, plugin, target):
    # These AAPCS64 targets support binary16 records. Identical register widths
    # must not make unnamed bfloat16 records look like binary16.
    if target in ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl", *EXTRA_ELF):
        kinds = ("BFloatPair", "BFloatArray", "NestedBFloat", "NestedPairs", "PackedQuad", "PackedHV")
    else:
        kinds = ("Vector", "Record", "Quad", "AlignedPair", "AlignedVectors")
    if target.startswith("aarch64-apple-"):
        kinds = ("BFloatPair", "BFloatArray", "NestedBFloat", "NestedPairs")
    for ty in kinds:
        src = b"#![feature(repr_simd, simd_ffi, f128)]\n" + mixed["SOURCE"] + f"""
#[repr(simd)] pub struct Vector([u32; 4]);
#[repr(C)] pub struct Record(Vector, Vector);
#[repr(C)] pub struct Quad(f128, f128);
#[repr(C, align(16))] pub struct AlignedPair(f64, f64);
#[repr(simd)] pub struct Short([u32; 2]);
#[repr(C, align(16))] pub struct AlignedVectors(Short, Short);
#[lang = "f16b"] #[repr(transparent)] pub struct BFloat(u16);
#[repr(C)] pub struct BFloatPair(BFloat, BFloat);
#[repr(C)] pub struct BFloatArray([BFloat; 2]);
#[repr(C)] pub struct NestedBFloat(BFloatPair, BFloat);
#[repr(C)] pub struct NestedPairs([BFloatPair; 2]);
#[repr(C, packed)] pub struct PackedQuad(f128, f128);
#[repr(C, packed)] pub struct PackedHV(Vector, Vector);
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_unnamed(
    sink: unsafe extern "C" fn(u64, ...) -> u64, word: u64, x: {ty},
) -> u64 {{ unsafe {{ sink(word, x) }} }}
""".encode()
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target", target,
                                   "--crate-type=lib", "--emit=obj=probe.o", "-Cpanic=abort", "-"],
                                  input=src, capture_output=True, cwd=tmp, timeout=90,
                                  env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
            if (proc.returncode != 1 or Path(tmp, "probe.o").exists()
                    or b"unsupported AArch64 variadic argument class" not in proc.stderr):
                raise AssertionError((target, ty, proc.stderr))


def main(compiler, plugin):
    wide = ("aarch64-unknown-linux-gnu", "aarch64-unknown-freebsd")
    apple = ("aarch64-apple-darwin", "aarch64-apple-ios-sim")
    windows = ("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm", "aarch64-uwp-windows-msvc")
    def verify(target, source, cases):
        stock = mixed["compile_code"](compiler, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, target, plugin, source)
        for label, sender, receiver in (("control",stock,stock),("send",rustle,stock),("receive",stock,rustle)):
            for send,recv,values,result,expected in cases:
                value = mixed["execute"](sender[send], receiver[recv], values, result,
                                         shadow=target == "aarch64-unknown-fuchsia",
                                         reserved_x18=target in ("aarch64-unknown-trusty", "aarch64-wrs-vxworks"))
                if value != expected:
                    raise AssertionError((target,label,recv,hex(value),hex(expected)))
        print(f"{target} passed {2*len(cases)} HFA/HVA cross-calls and {len(cases)} controls")

    for target in (*apple, *wide, "aarch64-unknown-linux-musl", *windows):
        if target in (apple[0], *wide, "aarch64-unknown-linux-musl", *windows):
            check_unnamed(compiler, plugin, target)
        kinds = ("f128", "V64", "V128")
        if target not in windows:
            kinds = ("f16", "BFloat") + kinds
        if target in wide:
            kinds += ("f32", "f64")
        source, cases = fixture(kinds, target in windows)
        verify(target, source, cases)
    for target in EXTRA_ELF:
        if target not in wide:
            check_unnamed(compiler, plugin, target)
        verify(target, *fixture(("f16", "f128", "V64", "V128"), unnamed=True))


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
