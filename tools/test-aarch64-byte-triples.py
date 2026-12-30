"""Cross-check padded and packed three-byte SIMD arguments and results on AArch64."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))


def fixture():
    src = ["#![feature(intrinsics, repr_simd, simd_ffi)]\n", mixed["SOURCE"].decode(), """
#[lang="freeze"] pub unsafe trait Freeze {}
#[lang="destruct"] pub trait Destruct {}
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
        for abi, gp in product(("C", "Rust"), (0, 5, 6, 7, 8, 9)):
            key = f"{ty}_{abi}_{gp}"
            sig = ", ".join([f"g{i}:u64" for i in range(gp)] + [f"v:{ty}", "tail:u64"])
            args = ", ".join(["a"] * gp + [f"{ty}([a as {elt},b as {elt},c as {elt}])", "b"])
            for i, want in enumerate(expected):
                send = f"send_{key}_{i}"
                recv = f"read_{key}_{int(i == 3)}"
                result = ty if i < 3 else "u64"
                body = f"unsafe {{ {ty}([{rotation}]) }}" if i < 3 else "tail"
                output = f"unsafe {{ {extract}(out,{i}) }} as u8 as u64" if i < 3 else "out"
                if i in (0, 3):
                    src.append(f'#[unsafe(no_mangle)] pub extern "{abi}" fn {recv}({sig})->{result} {{ {body} }}')
                src.append(f"""
#[unsafe(no_mangle)]
pub extern "C" fn {send}(sink:extern "{abi}" fn({sig})->{result},a:u64,b:u64,c:u64)->u64 {{
    let out = sink({args});
    let value = {output};
    value
}}
""")
                cases.append((send, recv, want))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target, level in product(mixed["TARGETS"], (0, 3)):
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
