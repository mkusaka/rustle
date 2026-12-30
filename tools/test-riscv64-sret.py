"""Check RV64 indirect results combined with fixed and variadic arguments."""
from itertools import product
from pathlib import Path
import runpy
import struct
import subprocess
import sys

va = runpy.run_path(str(Path(__file__).with_name("test-riscv64-variadic.py")))
rv = va["rv"]
PRELUDE = va["PRELUDE"] + """
#[repr(C)] pub struct Record { wide:u128, value:f64, last:u64 }
"""


def fixture():
    senders = [PRELUDE]
    receivers = [PRELUDE]
    cases = []
    for gp, fp, mode in product(range(11), (0, 1, 8, 9), ("fixed", "named", "unnamed")):
        if gp == fp == 0 and mode == "unnamed":
            continue
        key = f"{mode}_{gp}_{fp}"
        args = [f"p{i}:u64" for i in range(gp)] + [f"d{i}:f64" for i in range(fp)]
        vals = [str(i + 1) for i in range(gp)] + ["lo"] * fp
        if mode != "unnamed":
            args.append("wide:u128")
            vals.append("wide")
        reads = ""
        if mode == "fixed":
            args.extend(["value:f64", "last:u64"])
            vals.extend(["hi", "last"])
            caller_sig = receiver_sig = ",".join(args)
        else:
            caller_sig = ",".join(args + ["..."])
            receiver_sig = ",".join(args + ["mut ap:..."])
            vals.append("hi")
            reads = "let value:f64=unsafe{va_arg(&mut ap)};"
            if mode == "unnamed":
                vals.append("wide")
                reads += "let wide:u128=unsafe{va_arg(&mut ap)};"
            vals.append("last")
            reads += "let last:u64=unsafe{va_arg(&mut ap)};"
        senders.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "C" fn({caller_sig})->Record,last:u64,wide:u128,lo:f64,hi:f64
)->Record {{ unsafe{{sink({','.join(vals)})}} }}
""")
        receivers.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{key}({receiver_sig})->Record{{
    {reads} Record{{wide,value,last}}
}}
""")
        cases.append(key)
    return "\n".join(senders).encode(), "\n".join(receivers).encode(), cases


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    senders, receivers, cases = fixture()
    expected = struct.pack("<4Q", rv["FIRST"], rv["SECOND"], rv["FP"][1], rv["LAST"])
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl", "riscv64gc-unknown-none-elf"):
        stock = rv["compile_code"](compiler, objdump, target, "llvm", receivers)
        rustle = rv["compile_code"](compiler, objdump, target, plugin, receivers, linked=True)
        llvm_send = rv["compile_code"](compiler, objdump, target, "llvm", senders)
        rustle_send = rv["compile_code"](compiler, objdump, target, plugin, senders)
        for label, caller, callee in (("control", llvm_send, stock), ("send", rustle_send, stock),
                                      ("receive", llvm_send, rustle)):
            for key in cases:
                actual = rv["execute"](caller["send_" + key], callee["read_" + key], "record", False)
                if actual != expected:
                    raise AssertionError((target, label, key, actual.hex(), expected.hex()))
        print(f"{target} passed {2 * len(cases)} indirect-return calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
