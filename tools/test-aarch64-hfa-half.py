"""Cross-check fixed C calls with homogeneous float and vector records on AArch64."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
VALUES = [0x4321, 0x0045, 0x8001, 0x7e11, 0x1111, 0x7cac]
QUADS = [((0x7fff800000000000 + i) << 64) | (0x1020304050607080 + i) for i in range(6)]


def fixture(selected):
    src = ["#![feature(f16, f128, repr_simd, simd_ffi)]\n" + mixed["SOURCE"].decode() + """
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);
impl Copy for BFloat {}
impl Copy for f16 {}
impl Copy for f128 {}
#[repr(simd)] pub struct V64([u32; 2]);
#[repr(simd)] pub struct V128([u32; 4]);
impl Copy for V64 {}
impl Copy for V128 {}
"""]
    cases = []
    # The result selector tells the emulator how many bits to read
    # from v0. No floating-point conversion is performed on vectors.
    kinds = {
        "f16": (VALUES, "f16"), "BFloat": (VALUES, "f16"), "f128": (QUADS, "f128"),
        "V64": ([x & ((1 << 64) - 1) for x in QUADS], "f64"), "V128": (QUADS, "f128"),
    }
    layouts = [(ty, n, 0) for ty, n in product(selected, (2, 3, 4))]
    # Explicit alignment does not widen the fields. Include only records
    # whose size is still the exact sum of the members.
    for ty in ("f16", "BFloat"):
        if ty in selected:
            layouts.extend([(ty, 2, 4), (ty, 4, 4), (ty, 4, 8)])
    if "V64" in selected:
        layouts.extend([("V64", 2, 16), ("V64", 4, 16), ("V64", 4, 32)])
    for ty in ("V128", "f128"):
        if ty in selected:
            layouts.extend([(ty, 2, 32), (ty, 4, 32), (ty, 4, 64)])
    # Packing changes the record alignment but not its member slots.
    layouts.extend((ty, n, 1) for ty, n in product(selected, (2, 3, 4)))
    for ty, count, alignment in layouts:
        values, result = kinds[ty]
        # One or both records may spill. The second record and scalar tail
        # expose incorrect stack strides even when the first field survives.
        if alignment == 1:
            suffix, align = "Packed", ", packed"
            prefixes = (7, 9)
        else:
            suffix = f"Aligned{alignment}" if alignment else ""
            align = f", align({alignment})" if alignment else ""
            prefixes = (5, 7, 8, 9) if alignment not in (0, 16) else (0, 4, 5, 6, 7, 8, 9)
        record = f"H{count}{ty}{suffix}"
        fields = ", ".join([ty] * count)
        src.append(f"#[repr(C{align})] pub struct {record}({fields});")
        for prefix in prefixes:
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
            reads = [(f"a.{i}", values[i + 1]) for i in range(count)]
            reads += [(f"b.{i}", values[count - i]) for i in range(count)]
            reads.append(("tail", values[5]))
            for index, (field, expected) in enumerate(reads):
                recv = f"read_{key}_{index}"
                src.append(f"""
#[unsafe(no_mangle)]
pub extern "C" fn {recv}({sig}) -> {ty} {{ {field} }}
""")
                cases.append((f"send_{key}", recv, expected, values, result))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    small, narrow_cases = fixture(("f16", "BFloat", "V64"))
    large, wide_cases = fixture(("f128", "V128"))
    cases = narrow_cases + wide_cases
    for target, level in product(mixed["TARGETS"], (0, 3)):
        flag = f"-Copt-level={level}"
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", small, flag)
        # At O0 LLVM calls memcpy for 48- and 64-byte records. The
        # emulator only accepts self-contained function bodies.
        stock.update(mixed["compile_code"](compiler, objdump, target, "llvm", large, "-Copt-level=3"))
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, small, flag)
        rustle.update(mixed["compile_code"](compiler, objdump, target, plugin, large, flag))
        for label, caller, callee in (("control", stock, stock), ("send", rustle, stock),
                                      ("receive", stock, rustle)):
            for sender, recv, expected, values, result in cases:
                actual = mixed["execute"](caller[sender], callee[recv], values, result)
                if actual != expected:
                    raise AssertionError((target, level, label, recv, hex(actual), hex(expected)))
        print(f"{target} O{level}: {len(cases)} controls and {2 * len(cases)} mixed HFA/HVA calls passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
