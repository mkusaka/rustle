"""Pass C variadic arguments between LLVM and Rustle RV64 functions."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

rv = runpy.run_path(str(Path(__file__).with_name("test-riscv64-abi.py")))
PRELUDE = '#![feature(intrinsics,rustc_attrs,auto_traits)]\n' + rv["SOURCE"].decode() + """
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang = "va_list"]
#[repr(C)] pub struct VaList<'a> {
    pub stack:*mut u8,
    pub phantom:[&'a u8;0],
}
#[rustc_intrinsic] pub const unsafe fn va_arg<T>(ap:&mut VaList<'_>)->T;
"""


def fixture():
    senders = [PRELUDE]
    receivers = [PRELUDE]
    cases = []
    for gp, fp, named in product(range(11), (0, 1, 8, 9), (False, True)):
        if gp == fp == 0:
            continue
        key = f"{gp}_{fp}_{int(named)}"
        args = [f"p{i}:u64" for i in range(gp)] + [f"d{i}:f64" for i in range(fp)]
        vals = ["last"] * gp + ["lo"] * fp
        if named:
            args.append("wide:u128")
            vals.append("wide")
        sig = ",".join(args)
        tail = ["hi"] + ([] if named else ["wide"]) + ["lo", "last", "last as u32", "hi"]
        call = ",".join(vals + tail)
        reads = "let extra:f64=unsafe{va_arg(&mut ap)};"
        if not named:
            reads += "let wide:u128=unsafe{va_arg(&mut ap)};"
        reads += "let after:f64=unsafe{va_arg(&mut ap)};"
        reads += "let tail:u64=unsafe{va_arg(&mut ap)};"
        reads += "let narrow=unsafe{va_arg::<u32>(&mut ap)} as u64;"
        reads += "let end:f64=unsafe{va_arg(&mut ap)};"
        fields = [("extra", "f64", rv["FP"][1]), ("after", "f64", rv["FP"][0]),
                  ("wide", "u128", rv["FIRST"] | rv["SECOND"] << 64),
                  ("tail", "u64", rv["LAST"]), ("narrow", "u64", rv["LAST"] & 0xffffffff),
                  ("end", "f64", rv["FP"][1])]
        if fp:
            fields.append((f"d{fp-1}", "f64", rv["FP"][0]))
        for result in ("u64", "u128", "f64"):
            senders.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{result}(
    sink:unsafe extern "C" fn({sig},...)->{result},last:u64,wide:u128,lo:f64,hi:f64
)->{result} {{ unsafe{{sink({call})}} }}
""")
        for field, result, expected in fields:
            receivers.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{key}_{field}({sig},mut ap:...)->{result}{{
    {reads} {field}
}}
""")
            cases.append((f"send_{key}_{result}", f"read_{key}_{field}", result, expected))
    return "\n".join(senders).encode(), "\n".join(receivers).encode(), cases


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    senders, receivers, cases = fixture()
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl", "riscv64gc-unknown-none-elf"):
        stock = rv["compile_code"](compiler, objdump, target, "llvm", receivers)
        rustle = rv["compile_code"](compiler, objdump, target, plugin, receivers, linked=True)
        llvm_send = rv["compile_code"](compiler, objdump, target, "llvm", senders)
        rustle_send = rv["compile_code"](compiler, objdump, target, plugin, senders)
        for label, caller, callee in (("control", llvm_send, stock), ("send", rustle_send, stock),
                                      ("receive", llvm_send, rustle)):
            for send, recv, result, expected in cases:
                actual = rv["execute"](caller[send], callee[recv], result, False)
                if actual != expected:
                    raise AssertionError((target, label, recv, hex(actual), hex(expected)))
        print(f"{target} passed {2*len(cases)} variadic cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
