"""Call freestanding generic integer powers using all four scalar FP widths."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0]
LIB = "#![feature(intrinsics, f16, f128)]\n" + BASE.decode() + """
#[rustc_intrinsic] fn powi<T>(x: T, n: i32) -> T;
"""
MAIN = """#![feature(f16, f128)]
use std::hint::black_box;
fn main() {
"""
for ty in ("f16", "f32", "f64", "f128"):
    signature = f"fn power_{ty}(x: {ty}, n: i32) -> {ty}"
    LIB += f'#[unsafe(no_mangle)] pub extern "C" {signature} {{ powi(x, n) }}\n'
    MAIN += f"""
    unsafe extern "C" {{ {signature}; }}
    for (base, exponent, expected) in [
        (-2.0{ty}, -3, -0.125{ty}), (-0.0, 3, -0.0),
        (-1.0, i32::MIN, 1.0), (-1.0, i32::MAX, -1.0),
        (-1.0, 16_777_217, -1.0), (0.0, 0, 1.0),
        (-2.0, 3, -8.0), (-0.0, -3, {ty}::NEG_INFINITY),
    ] {{
        let actual = unsafe {{ power_{ty}(black_box(base), black_box(exponent)) }};
        assert_eq!(actual.to_bits(), expected.to_bits(), "{ty} exponent {{exponent}}");
    }}
"""
MAIN += "}\n"


def check(compiler, plugin, target):
    cpu = target.split("-")[0]
    arch = cpu.removesuffix("gc")
    if cpu not in ("riscv64gc", "aarch64", "x86_64") or target not in (
            cpu + "-unknown-linux-gnu", cpu + "-unknown-linux-musl"):
        raise SystemExit(f"unsupported target {target}")
    cross = arch != os.uname().machine
    prefix = arch + "-linux-gnu-" if cross else ""
    flags = [compiler, "--target", target, "--edition=2024", "-Cpanic=abort", f"-Zcodegen-backend={plugin}"]
    runner = [f"qemu-{arch}"] if cross else []
    if target.endswith("musl"):
        flags += ["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"]
    elif cross:
        runner += ["-L", os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", f"/usr/{arch}-linux-gnu")]
    with tempfile.TemporaryDirectory() as tmp:
        def run(*args, source=None):
            subprocess.run(args, input=source, text=True, cwd=tmp, check=True, timeout=120)

        for level in (0, 3):
            run(*flags, f"-Copt-level={level}", "--crate-name=power", "--crate-type=lib",
                "--emit=obj", "-o", "power.o", "-", source=LIB)
            run(prefix + "ar", "crs", "libpower.a", "power.o")
            run(*flags, f"-Copt-level={level}", "--crate-name=main", f"-Clinker={prefix}gcc",
                "-Clink-arg=-fuse-ld=bfd", "-Lnative=.", "-lstatic=power", "-o", "probe", "-", source=MAIN)
            run(*runner, "./probe")
            print(f"{target} O{level} integer powers passed", flush=True)


if __name__ == "__main__":
    compiler, plugin, target = sys.argv[1:]
    check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target)
