"""Cross-call AAPCS64 C variadic functions with named floating aggregates."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
TAIL = 0x7ff8000034567890


def fixture(kinds):
    src = ["#![feature(f16)]\n" + h["PRELUDE"] + """
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);
impl Copy for BFloat {}
impl Copy for f16 {}
"""]
    payloads = {"f16": 0x7e11, "BFloat": 0x7fc1,
                "f32": 0xffc12340, "f64": 0xfff8000012345000}
    cases = []
    for n, ty in product((1, 2, 3, 4), kinds):
        record = f"Record{n}{ty}"
        decl = ",".join(f"x{i}:{ty}" for i in range(n))
        src.append(f"#[repr(C)] pub struct {record} {{ {decl} }}")
        base = payloads[ty]
        values = [base+i for i in range(n)] + [TAIL]
        for gp, fp in product((7, 9), (5, 7, 8, 9)):
            key = f"{ty}_{n}_{gp}_{fp}"
            fields = [f"g{i}:u64" for i in range(gp)] + [f"f{i}:{ty}" for i in range(fp)]
            sig = ",".join(fields + [f"record:{record}"])
            init = ",".join(f"x{i}:x{i}" for i in range(n))
            args = ",".join(["word"]*gp + ["x0"]*fp + [f"{record}{{{init}}}", "tail", "last"])
            for result in sorted({ty,"u64","f64"}):
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{result}(
    sink:unsafe extern "C" fn({sig},...)->{result},word:u64,last:u64,{decl},tail:f64
)->{result} {{unsafe{{sink({args})}}}}
""")
            reads = [(f"record.x{i}",ty,values[i]) for i in range(n)]
            reads += [("tail","f64",TAIL), ("last","u64",mixed["FIRST"])]
            for i,(expr,result,expected) in enumerate(reads):
                recv = f"read_{key}_{i}"
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},mut ap:...)->{result}{{
    let tail:f64=unsafe{{va_arg(&mut ap)}};
    let last:u64=unsafe{{va_arg(&mut ap)}};
    {expr}
}}
""")
                register = "f16" if result == "BFloat" else result
                cases.append((f"send_{key}_{result}", recv, values, register, expected))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    wide = ("aarch64-unknown-linux-gnu", "aarch64-unknown-freebsd")
    for target in (*wide, "aarch64-apple-darwin", "aarch64-unknown-linux-musl"):
        kinds = ("f16", "BFloat")
        if target in wide:
            kinds += ("f32", "f64")
        source, cases = fixture(kinds)
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("control",stock,stock),("send",rustle,stock),("receive",stock,rustle)):
            for send,recv,values,result,expected in cases:
                value = mixed["execute"](sender[send], receiver[recv], values, result)
                if value != expected:
                    raise AssertionError((target,label,recv,hex(value),hex(expected)))
        print(f"{target} passed {2*len(cases)} HFA cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
