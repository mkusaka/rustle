"""Cross-check padded and packed three-byte SIMD arguments and results on AArch64."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

helpers = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = helpers["mixed"]


def fixture():
    src = ["#![feature(repr_simd, simd_ffi)]\n", helpers["PRELUDE"], """
#[rustc_intrinsic] pub const unsafe fn simd_extract<T,U>(x:T, idx:u32)->U;
"""]
    cases = []
    # Rotate the elements so that returning an untouched argument in its
    # original register cannot mask a mismatch in both directions.
    expected = (mixed["FIRST"] & 255, mixed["SECOND"] & 255, mixed["LAST"] & 255, mixed["FIRST"])
    for elt, packed in product(("u8", "i8"), (False, True)):
        ty = f"V{elt}{int(packed)}"
        layout = "simd, packed" if packed else "simd"
        src.append(f"#[repr({layout})] pub struct {ty}([{elt}; 3]); impl Copy for {ty} {{}}")
        extract = f"simd_extract::<{ty}, {elt}>"
        rotation = ", ".join(f"{extract}(v,{i})" for i in (1, 2, 0))
        for convention, gp in product(("C", "Rust", "variadic"), (0, 4, 5, 6, 7, 8, 9)):
            variadic = convention == "variadic"
            key = f"{ty}_{convention}_{gp}"
            abi = 'unsafe extern "C"' if variadic else f'extern "{convention}"'
            sig = ", ".join([f"g{i}:u64" for i in range(gp)] + [f"v:{ty}"])
            suffix = "mut ap:..." if variadic else "tail:u64"
            param = "..." if variadic else "u64"
            tail = "unsafe { va_arg(&mut ap) }" if variadic else "tail"
            args = ", ".join(["a"] * gp + [f"{ty}([a as {elt},b as {elt},c as {elt}])", "b"])
            call = f"unsafe {{ sink({args}) }}" if variadic else f"sink({args})"
            for i, want in enumerate(expected):
                send = f"send_{key}_{i}"
                recv = f"read_{key}_{int(i == 3)}"
                result = ty if i < 3 else "u64"
                body = f"unsafe {{ {ty}([{rotation}]) }}" if i < 3 else tail
                output = f"unsafe {{ {extract}(out,{i}) }} as u8 as u64" if i < 3 else "out"
                if i in (0, 3):
                    src.append(f'#[unsafe(no_mangle)] pub {abi} fn {recv}({sig},{suffix})->{result} {{ {body} }}')
                src.append(f"""
#[unsafe(no_mangle)]
pub extern "C" fn {send}(sink:{abi} fn({sig},{param})->{result},a:u64,b:u64,c:u64)->u64 {{
    let out = {call};
    let value = {output};
    value
}}
""")
                cases.append((send, recv, want))
    return "\n".join(src).encode(), cases


def check_unnamed(compiler, plugin, target):
    reject = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-half.py")))["reject"]
    src = "#![feature(repr_simd, simd_ffi)]\n" + helpers["PRELUDE"] + """
#[repr(simd)] pub struct Bytes([u8; 3]);
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send(sink:unsafe extern "C" fn(u64, ...) -> u64, v:Bytes) -> u64 {
    unsafe { sink(0, v) }
}
"""
    reject(compiler, plugin, target, src, b"unsupported AArch64 variadic argument class")


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target, level in product(mixed["TARGETS"], (0, 3)):
        if "windows" in target and level == 0:
            check_unnamed(compiler, plugin, target)
        flag = f"-Copt-level={level}"
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source, flag)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source, flag)
        for label, sender, receiver in (
            ("control", stock, stock), ("send", rustle, stock), ("receive", stock, rustle),
        ):
            for send, recv, want in cases:
                actual = mixed["execute"](sender[send], receiver[recv], [], "u64")
                if actual != want:
                    raise AssertionError((target, level, label, send, actual, want))
        print(f"{target} O{level}: {len(cases)} controls and {2 * len(cases)} mixed SIMD triple calls passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
