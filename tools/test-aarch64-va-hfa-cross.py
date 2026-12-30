"""Exercise AArch64 homogeneous float records in C variadic calls."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

helpers = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = helpers["mixed"]


def fixture(apple=False, windows=False):
    src = [helpers["PRELUDE"]]
    receivers = []
    senders = set()
    cases = []
    for ty, size in product(("f32", "f64"), (1, 2, 3, 4)):
        record = f"H{size}{ty}"
        fields = ",".join(f"f{i}:{ty}" for i in range(size))
        src.append(f"#[repr(C)] pub struct {record} {{ {fields} }}")
        seed = 0xffc12340 if ty == "f32" else 0xfff8000012340000
        values = [helpers["FP"][0]] + [seed + i for i in range(size)]
        # Leave space for a following double, exactly fit, or spill.
        prefixes = product((7 - size, 8 - size, 9 - size, 9), (7, 9))
        if windows:
            # Windows uses the integer bank for every variadic parameter.
            prefixes = product((0,), (1, 4, 5, 6, 7, 8, 9))
        for fp, gp in prefixes:
            key = f"{record}_{fp}_{gp}"
            prefix = ["u64"] * gp + ["f64"] * fp
            named = ",".join(f"a{i}:{t}" for i, t in enumerate(prefix))
            args = ",".join(["1"] * gp + ["1.0"] * fp + ["h", "d", "last"])
            reads = [(ty, "", f"h.f{i}", values[i + 1]) for i in range(size)]
            reads += [("f64", "", "unsafe{va_arg(&mut ap)}", values[0]),
                      ("u64", "let _:f64=unsafe{va_arg(&mut ap)};", "unsafe{va_arg(&mut ap)}", mixed["LAST"])]
            for i, (result, setup, expr, expected) in enumerate(reads):
                recv = f"read_{key}_{i}"
                receivers.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}(
    {named}, h:{record}, mut ap:...
) -> {result} {{ {setup} {expr} }}
""")
                # The receiver names the HFA. Darwin unnamed HFAs must
                # always be on the stack. At fp=9 all SIMD registers are
                # full and the stack is already aligned to a whole word.
                for fixed in ((True,) if apple and fp != 9 else (False, True)):
                    send = f"send_{key}_{result}_{int(fixed)}"
                    if send not in senders:
                        senders.add(send)
                        sig = ",".join(prefix + ([record] if fixed else []))
                        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {send}(
    sink:unsafe extern "C" fn({sig}, ...)->{result}, last:u64, d:f64, h:{record}
) -> {result} {{ unsafe {{ sink({args}) }} }}
""")
                    cases.append((send, recv, values, result, expected))
    source = "\n".join(src + receivers).encode()
    # Windows VaList definitions are currently LLVM-only.
    return source, "\n".join(src).encode() if windows else source, cases


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    for target in (*mixed["TARGETS"], "aarch64-unknown-linux-musl"):
        windows = "windows" in target
        source, plugin_source, cases = fixture("apple" in target, windows)
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, plugin_source)
        for label, sender, receiver in (("control", stock, stock), ("send", rustle, stock),
                                        ("receive", stock, rustle)):
            if windows and label == "receive":
                continue
            for send, recv, values, result, expected in cases:
                actual = mixed["execute"](sender[send], receiver[recv], values, result)
                if actual != expected:
                    raise AssertionError((target, label, send, recv, actual, expected))
        print(f"{target} passed {(1 if windows else 2) * len(cases)} variadic HFA calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
