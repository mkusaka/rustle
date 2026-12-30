"""Check AAPCS64 scalar variadic FP values across the register/stack boundary."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
VALUES = [0xffff8000112233445566778899aabbcc, 0x7fff9876aabbccddeeff001123456789,
          0x7ff800008899aabb, 0x7e22]


def fixture(reduced=False):
    src = ["#![feature(f128,f16)]\n" + h["PRELUDE"]]
    cases = []
    for n, named in product((1, 5, 7, 8, 9, 11), ("f64", "f128", "f16")):
        if reduced and (n not in (7,9) or named == "f16"):
            continue
        key = f"{n}_{named}"
        sig = ",".join(f"p{i}:{named}" for i in range(n))
        arg = {"f128": "q0", "f64": "d", "f16": "half"}[named]
        tail = [("f128","q1",VALUES[1]), ("f64","d",VALUES[2]),
                ("f128","q0",VALUES[0]), ("u64","word",mixed["LAST"])] * 4
        args = ",".join([arg]*n + [expr for _, expr, _ in tail])
        for result in ("f128", "f64", "u64", named) if named == "f16" else ("f128", "f64", "u64"):
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{result}(
    sink:unsafe extern "C" fn({sig},...)->{result},word:u64,q0:f128,q1:f128,d:f64,half:f16
)->{result} {{unsafe{{sink({args})}}}}
""")
        reads = ""
        for i,(result,_,expected) in enumerate([(named,arg,VALUES[{"f128":0,"f64":2,"f16":3}[named]])] + tail):
            value = f"p{n-1}"
            if i:
                value = f"a{i}"
                reads += f"let {value}:{result}=unsafe{{va_arg(&mut ap)}};\n"
            recv = f"read_{key}_{i}"
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},mut ap:...)->{result}{{
    {reads} {value}
}}
""")
            cases.append((f"send_{key}_{result}", recv, result, expected))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    targets = ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl",
               "aarch64-apple-darwin", "aarch64-apple-ios-sim",
               "aarch64-linux-android", "aarch64-unknown-freebsd", "aarch64-unknown-netbsd",
               "aarch64-unknown-openbsd", "aarch64-unknown-managarm-mlibc", "aarch64-unknown-illumos",
               "aarch64-unknown-redox", "aarch64-unknown-hermit", "aarch64-unknown-none")
    for target in targets:
        source, cases = fixture(target not in targets[:4])
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("control",stock,stock),("send",rustle,stock),("receive",stock,rustle)):
            for send,recv,result,expected in cases:
                value = mixed["execute"](sender[send],receiver[recv],VALUES,result)
                if value != expected:
                    raise AssertionError((target,label,recv,hex(value),hex(expected)))
        print(f"{target} passed {2*len(cases)} FP cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
