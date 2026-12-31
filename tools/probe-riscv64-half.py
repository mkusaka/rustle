"""Verify no_core half-precision intrinsics on LP64D with a Rust caller."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0].decode()
lib = "#![feature(intrinsics, f16)]\n" + BASE + """
impl Copy for f16 {}
"""
main = """#![feature(f16)]
fn main() {
"""
for op, args, expected in (
    ("floor", (-1.25,), -2.0), ("ceil", (-1.25,), -1.0),
    ("trunc", (-1.25,), -1.0), ("round", (-2.5,), -3.0),
    ("round_ties_even", (-2.5,), -2.0), ("sqrt", (2.25,), 1.5),
    ("fma", (1.015625, 0.984375, -1.0), -0.000244140625),
    ("fmuladd", (2.0, 3.0, -1.0), 5.0),
    ("sin", (-0.0,), -0.0), ("cos", (0.0,), 1.0),
    ("exp", (0.0,), 1.0), ("exp2", (3.0,), 8.0),
    ("log", (1.0,), 0.0), ("log2", (0.25,), -2.0),
    ("log10", (10.0,), 1.0), ("powf", (-2.0, 3.0), -8.0),
):
    names = "xyz"[:len(args)]
    formals = ", ".join(f"{name}: T" for name in names)
    values = ", ".join(f"{x}f16" for x in args)
    lib += f"""
#[rustc_intrinsic] fn {op}<T>({formals}) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn call_{op}({formals.replace(': T', ': f16')}) -> f16 {{
    {op}({', '.join(names)})
}}
"""
    main += f"""    unsafe extern "C" {{ fn call_{op}({formals.replace(': T', ': f16')}) -> f16; }}
    assert_eq!(unsafe {{ call_{op}({values}) }}.to_bits(), ({expected}f16).to_bits(), "{op}");
"""
for op, args, expected in (
    ("fabs", (0xfc01,), 0x7c01), ("copysignf16", (0x7c01, 0x8000), 0xfc01),
    ("minimumf16", (0, 0x8000), 0x8000), ("maximumf16", (0x8000, 0), 0),
    ("minimum_number_nsz_f16", (0x7e00, 0x3c00), 0x3c00),
    ("maximum_number_nsz_f16", (0x3c00, 0x7e00), 0x3c00),
):
    names = "xy"[:len(args)]
    formals = ", ".join(f"{name}: f16" for name in names)
    values = ", ".join(f"f16::from_bits({x})" for x in args)
    sig = "fabs<T>(x: T) -> T" if op == "fabs" else f"{op}({formals}) -> f16"
    lib += f"""
#[rustc_intrinsic] fn {sig};
#[unsafe(no_mangle)]
pub extern "C" fn call_{op}({formals}) -> f16 {{
    {op}({', '.join(names)})
}}
"""
    main += f"""    unsafe extern "C" {{ fn call_{op}({formals}) -> f16; }}
    assert_eq!(unsafe {{ call_{op}({values}) }}.to_bits(), {expected}, "{op}");
"""
main += "}\n"

if __name__ == "__main__":
    compiler, plugin, target = sys.argv[1:]
    if target not in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"):
        raise SystemExit(f"unsupported target {target}")
    compiler = Path(compiler).resolve(strict=True)
    plugin = Path(plugin).resolve(strict=True)
    gcc = "riscv64-linux-gnu-"
    flags = [compiler, "--target", target, "--edition=2024", "-Cpanic=abort", f"-Zcodegen-backend={plugin}"]
    runner = ["qemu-riscv64"]
    if target.endswith("musl"):
        flags += ["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"]
    else:
        runner += ["-L", os.getenv("QEMU_RISCV64_LD_PREFIX", "/usr/riscv64-linux-gnu")]
    with tempfile.TemporaryDirectory() as temp:
        def run(*cmd, source=None):
            subprocess.run(cmd, cwd=temp, check=True, timeout=120, text=True, input=source)

        for level in (0, 3):
            run(*flags, f"-Copt-level={level}", "--crate-name=math", "--crate-type=lib",
                "--emit=obj", "-o", "math.o", "-", source=lib)
            run(gcc + "ar", "crs", "libmath.a", "math.o")
            run(*flags, f"-Copt-level={level}", "--crate-name=main", f"-Clinker={gcc}gcc",
                "-Clink-arg=-fuse-ld=bfd", "-Lnative=.", "-lstatic=math", "-o", "probe", "-", source=main)
            run(*runner, "./probe")
            print(f"{target} O{level} half intrinsics passed", flush=True)
