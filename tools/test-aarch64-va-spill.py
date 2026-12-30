"""Check Windows ARM64 variadic records before and after a SIMD spill."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
TAIL = 0x7ff8000034567890


def fixture():
    src = ["#![feature(repr_simd,simd_ffi)]\n" + h["PRELUDE"] + """
#[repr(simd)] pub struct V64([u32; 2]);
#[repr(simd)] pub struct V128([u32; 4]);
impl Copy for V64 {}
impl Copy for V128 {}
#[repr(C)] pub struct Words(u64, u64);
#[repr(C)] pub struct Singles(f32, f32);
#[repr(C)] pub struct Doubles(f64, f64);
#[rustc_intrinsic] pub const unsafe fn transmute<T,U>(a:T)->U;
"""]
    cases = []
    records = (
        ("Words", "Words(word, last)", "pair.1", "u64", mixed["FIRST"]),
        ("Singles", "Singles(a, b)", "pair.1", "f32", 0x40200000),
        ("Doubles", "Doubles(tail, tail)", "pair.1", "f64", TAIL),
        ("u128", "transmute::<Words,u128>(Words(word,last))",
         "unsafe { transmute::<u128,Words>(pair) }.1", "u64", mixed["FIRST"]),
    )
    for width, gp, after, row in product((64, 128), (6, 7, 8, 9), (False, True), records):
        # A SIMD spill while integer registers are still available would
        # interrupt the consecutive words read by va_arg.
        if after and gp < 8:
            continue
        ty, value, read, result, expected = row
        key = f"{ty}_{width}_{gp}_{int(after)}"
        vec = f"V{width}"
        bits = 0x102030405060708090a0b0c0d0e0f101 & ((1 << width) - 1)
        values = [bits, TAIL, 0x3f800000, 0x40200000]
        fields = [(f"g{i}:u64", "word") for i in range(gp)]
        vectors = [(f"v{i}:{vec}", "v") for i in range(9)]
        record = [(f"pair:{ty}", value)]
        fields.extend(vectors + record if after else record + vectors)
        sig = ",".join(f for f, _ in fields)
        args = ",".join(a for _, a in fields)
        reads = [(read, result, expected), ("v8", vec, bits),
                 ("tail", "f64", TAIL), ("last", "u64", mixed["FIRST"])]
        for ret in sorted({r for _, r, _ in reads}):
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{ret}(
    sink:unsafe extern "C" fn({sig}, ...)->{ret},word:u64,last:u64,v:{vec},tail:f64,a:f32,b:f32
)->{ret} {{unsafe{{sink({args},tail,last)}}}}
""")
        for i, (expr, ret, wanted) in enumerate(reads):
            recv = f"read_{key}_{i}"
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},mut ap:...)->{ret}{{
    let tail:f64=unsafe{{va_arg(&mut ap)}};
    let last:u64=unsafe{{va_arg(&mut ap)}};
    {expr}
}}
""")
            register = f"f{width}" if ret == vec else ret
            cases.append((f"send_{key}_{ret}", recv, values, register, wanted))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target in ("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm", "aarch64-uwp-windows-msvc"):
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("control", stock, stock), ("send", rustle, stock),
                                        ("receive", stock, rustle)):
            for send, recv, values, result, expected in cases:
                value = mixed["execute"](sender[send], receiver[recv], values, result)
                if value != expected:
                    raise AssertionError((target, label, recv, hex(value), hex(expected)))
        print(f"{target} passed {2*len(cases)} SIMD spill cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
