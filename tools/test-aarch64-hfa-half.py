"""Cross-check fixed C calls with homogeneous f16 and bfloat16 records on AArch64."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
VALUES = [0x4321, 0x0045, 0x8001, 0x7e11, 0x1111, 0x7cac]


def fixture():
    src = ["#![feature(f16)]\n" + mixed["SOURCE"].decode() + """
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);
impl Copy for BFloat {}
impl Copy for f16 {}
"""]
    cases = []
    for ty, count in product(("f16", "BFloat"), (2, 3, 4)):
        record = f"H{count}{ty}"
        fields = ", ".join([ty] * count)
        src.append(f"#[repr(C)] pub struct {record}({fields});")
        # One or both records may spill. The second record and scalar tail
        # expose incorrect stack strides even when the first field survives.
        for prefix in range(4, 10):
            key = f"{record}_{prefix}"
            params = [f"p{i}: {ty}" for i in range(prefix)]
            sig = ", ".join(params + [f"a: {record}", f"b: {record}", f"tail: {ty}"])
            lanes = [f"h{i + 1}" for i in range(count)]
            first = f"{record}({', '.join(lanes)})"
            second = f"{record}({', '.join(reversed(lanes))})"
            args = ", ".join(["h0"] * prefix + [first, second, "h5"])
            inputs = ", ".join(f"h{i}: {ty}" for i in range(6))
            src.append(f"""
#[unsafe(no_mangle)]
pub extern "C" fn send_{key}(sink: extern "C" fn({sig}) -> {ty}, {inputs}) -> {ty} {{
    sink({args})
}}
""")
            reads = [(f"a.{i}", VALUES[i + 1]) for i in range(count)]
            reads += [(f"b.{i}", VALUES[count - i]) for i in range(count)]
            reads.append(("tail", VALUES[5]))
            for index, (field, expected) in enumerate(reads):
                recv = f"read_{key}_{index}"
                src.append(f"""
#[unsafe(no_mangle)]
pub extern "C" fn {recv}({sig}) -> {ty} {{ {field} }}
""")
                cases.append((f"send_{key}", recv, expected))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target, level in product(mixed["TARGETS"], (0, 3)):
        flag = f"-Copt-level={level}"
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source, flag)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source, flag)
        for label, caller, callee in (("control", stock, stock), ("send", rustle, stock),
                                      ("receive", stock, rustle)):
            for sender, recv, expected in cases:
                actual = mixed["execute"](caller[sender], callee[recv], VALUES, "f16")
                if actual != expected:
                    raise AssertionError((target, level, label, recv, hex(actual), hex(expected)))
        print(f"{target} O{level}: {len(cases)} controls and {2 * len(cases)} mixed half HFA calls passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
