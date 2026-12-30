"""Check named Darwin half and quad arguments and Windows ARM64 variadic quads."""
from itertools import product
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

helpers = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = helpers["mixed"]
FIRST = 0x8134
HALF = 0x7e52
QUADS = [0xffff80000000123456789abc12348134, 0x7fff9876abcd12345678901234567e52]
DOUBLE = 0x7ff8000011223344
LAST = 0xfff8000055667788


def fixture(windows=False):
    src = ["#![feature(f16, f128)]\n" + helpers["PRELUDE"] + """
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);
impl Copy for BFloat {}
impl Copy for f16 {}
impl Copy for f128 {}
"""]
    cases = []
    if windows:
        # Binary128 uses q0..q7 independently of f64 and integer parameters.
        shapes = [(gp, n, "f128") for gp, n in product((0, 1, 5, 6, 7, 8, 9, 10), (1, 7, 8))]
        # Once x0..x7 are occupied, spilled quads precede the entire suffix.
        shapes.extend((gp, n, "f128") for gp, n in product((8, 9, 10), (9, 10, 11)))
    else:
        # Nine through thirteen named values cross both the register boundary
        # and an eight-byte alignment boundary before the unnamed arguments.
        shapes = product((0,), (1, 7, 8, 9, 10, 11, 12, 13), ("f16", "BFloat", "f128"))
    for gp, n, ty in shapes:
        inputs = QUADS if ty == "f128" else [FIRST, HALF]
        key = f"{ty}_{gp}_{n}"
        prefix = ["u64" if i % 2 == 0 else "f64" for i in range(gp)]
        sig = ", ".join([f"g{i}: {t}" for i, t in enumerate(prefix)] + [f"p{i}: {ty}" for i in range(n)])
        args = ["9" if t == "u64" else "1.25" for t in prefix]
        actuals = ", ".join(args + ["first"] * (n - 1) + ["h", "d", "word", "last"])
        for result in (ty, "f64", "u64"):
            src.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_{key}_{result}(
    sink: unsafe extern "C" fn({sig}, ...) -> {result}, word: u64, first: {ty}, h: {ty}, d: f64, last: f64,
) -> {result} {{ unsafe {{ sink({actuals}) }} }}
""")
        reads = ""
        for index, (result, expected) in enumerate([
            (ty, inputs[1]), ("f64", DOUBLE), ("u64", mixed["LAST"]), ("f64", LAST),
        ]):
            value = f"p{n - 1}"
            if index:
                value = f"a{index}"
                reads += f"let {value}: {result} = unsafe {{ va_arg(&mut ap) }};\n"
            recv = f"read_{key}_{index}"
            src.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {recv}({sig}, mut ap: ...) -> {result} {{
    {reads} {value}
}}
""")
            register = "f16" if result == "BFloat" else result
            cases.append((f"send_{key}_{result}", recv, inputs + [DOUBLE, LAST], register, expected))
    return "\n".join(src).encode(), cases


def reject(compiler, plugin, target, src, message):
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target", target,
                                 "--crate-type=lib", "--emit=obj=probe.o", "-Cpanic=abort", "-"],
                                input=src.encode(), capture_output=True, cwd=tmp, timeout=90,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        if result.returncode != 1 or Path(tmp, "probe.o").exists() or message not in result.stderr:
            raise AssertionError((target, src, result.stderr))


def check_unsupported(compiler, plugin, target):
    windows = "windows" in target
    types = ("f16", "BFloat", "f128") if windows else ("f16", "BFloat")
    prelude = "#![feature(f16, f128)]\n" + helpers["PRELUDE"] + """
#[lang = "f16b"] #[repr(transparent)] pub struct BFloat(u16);
impl Copy for f128 {}
"""
    for ty in types:
        src = prelude + f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_unnamed(
    sink: unsafe extern "C" fn(u64, ...) -> u64, word: u64, h: {ty},
) -> u64 {{ unsafe {{ sink(word, h) }} }}
"""
        reject(compiler, plugin, target, src, b"unsupported AArch64 variadic argument class")
    if windows:
        # The ninth named quad would interrupt the contiguous va_list.
        for ty, count in (("f16", 1), ("BFloat", 1), ("f128", 9)):
            sig = ", ".join(f"p{i}: {ty}" for i in range(count))
            args = ", ".join(["h"] * count + ["word"])
            send = prelude + f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send(
    sink: unsafe extern "C" fn({sig}, ...) -> u64, word: u64, h: {ty},
) -> u64 {{ unsafe {{ sink({args}) }} }}
"""
            recv = prelude + f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read({sig}, mut ap: ...) -> u64 {{ unsafe {{ va_arg(&mut ap) }} }}
"""
            reject(compiler, plugin, target, send, b"unsupported AArch64 variadic argument class")
            reject(compiler, plugin, target, recv, b"unsupported Windows ARM64 fixed parameter")


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    for target in ("aarch64-apple-darwin", "aarch64-apple-ios-sim", "aarch64-pc-windows-msvc",
                   "aarch64-pc-windows-gnullvm", "aarch64-uwp-windows-msvc"):
        source, cases = fixture("windows" in target)
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("control", stock, stock), ("send", rustle, stock),
                                        ("receive", stock, rustle)):
            for send, recv, inputs, result, expected in cases:
                actual = mixed["execute"](sender[send], receiver[recv], inputs, result)
                if actual != expected:
                    raise AssertionError((target, label, recv, hex(expected), hex(actual)))
        check_unsupported(compiler, plugin, target)
        print(f"{target}: {len(cases)} controls and {2 * len(cases)} mixed variadic half/quad calls passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
