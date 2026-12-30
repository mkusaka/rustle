"""Check named AAPCS64 SIMD arguments and the following variadic scalars."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
TAIL = 0x7ff8000034567890


def vectors():
    src = ["#![feature(repr_simd, simd_ffi, f16)]\n" + h["PRELUDE"]]
    cases = []
    elements = ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "f16", "f32", "f64")
    for elt, width in product(elements, (64, 128)):
        ty = f"V{width}{elt}"
        src.append(f"#[repr(simd)] pub struct {ty}([{elt}; {width // int(elt[1:])}]);")
        src.append(f"impl Copy for {ty} {{}}")
        word = 0x102030405060708090a0b0c0d0e0f101 & ((1 << width) - 1)
        values = [word, word ^ 0xff, TAIL]
        # Test the last register and the first spill for each lane type.
        prefix = (1, 7, 8, 9, 10) if elt in ("u8", "u32", "f32") else (8, 9)
        for gp, fp in product((7, 9), prefix):
            key = f"{ty}_{gp}_{fp}"
            fields = [f"g{i}:u64" for i in range(gp)] + [f"f{i}:{ty}" for i in range(fp)]
            sig = ", ".join(fields)
            args = ", ".join(["word"] * gp + ["first"] * (fp - 1) + ["value", "tail", "last"])
            for result, expr, register, expected in (
                (ty, f"f{fp - 1}", f"f{width}", values[1]),
                ("f64", "tail", "f64", TAIL),
                ("u64", "last", "u64", mixed["FIRST"]),
            ):
                sender, recv = f"send_{key}_{result}", f"read_{key}_{result}"
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {sender}(
    sink: unsafe extern "C" fn({sig}, ...) -> {result}, word:u64, last:u64,
    first:{ty}, value:{ty}, tail:f64,
) -> {result} {{ unsafe {{ sink({args}) }} }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},mut ap:...)->{result}{{
    let tail:f64=unsafe{{va_arg(&mut ap)}};
    let last:u64=unsafe{{va_arg(&mut ap)}};
    {expr}
}}
""")
                cases.append((sender, recv, values, register, expected))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    targets = (
        "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl", "aarch64-unknown-freebsd",
        "aarch64-apple-darwin", "aarch64-apple-ios-sim",
    )
    source, cases = vectors()
    for target, level in product(targets, (0, 3)):
        flag = f"-Copt-level={level}"
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source, flag)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source, flag)
        for label, sender, receiver in (
            ("control", stock, stock), ("send", rustle, stock), ("receive", stock, rustle),
        ):
            for send, recv, values, result, expected in cases:
                actual = mixed["execute"](sender[send], receiver[recv], values, result)
                if actual != expected:
                    raise AssertionError((target, level, label, recv, hex(actual), hex(expected)))
        print(f"{target} O{level}: {len(cases)} controls and {2 * len(cases)} mixed variadic SIMD calls passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
