#!/usr/bin/env python3
"""Compare portable-simd's dependency-free integration tests with the pinned nightly."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
NIGHTLY = runpy.run_path(str(TOOLS / "bench-crate.py"))["TOOLCHAIN"]
TARGETS = {"aarch64-unknown-linux-gnu": "aarch64", "riscv64gc-unknown-linux-gnu": "riscv64"}
SUITES = ("autoderef", "masked_load_store", "swizzle", "to_bytes", "try_from_slice")


def run_tests(command, root, crate, suite, env, runner):
    library = root / "libcore_simd.rlib"
    binary = root / "portable"
    for args in (
        ["--crate-name=core_simd", "--crate-type=rlib", "--cfg", 'feature="as_crate"',
         "--cfg", 'feature="std"', crate / "src/lib.rs", "-o", library],
        ["--test", "-Aunused_attributes", "--extern", f"core_simd={library}", suite, "-o", binary],
    ):
        subprocess.run([*command, "--edition=2024", *args], env=env, cwd=root,
                       check=True, timeout=900)
    output = subprocess.check_output([*runner, binary, "--test-threads=1"], cwd=root,
                                     env=env, text=True, timeout=120)
    passed = sorted(re.findall(r"^test (.+?) \.\.\. ok$", output, re.M))
    if ("test result: ok." not in output
            or {name.partition("::")[0] for name in passed} != set(SUITES)):
        raise SystemExit("incomplete portable SIMD test results")
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("backend", type=Path)
    parser.add_argument("--target", choices=TARGETS, help="build upstream tests for a GNU/Linux target")
    args = parser.parse_args()
    control = ["rustc", NIGHTLY]
    reference_env = dict(os.environ)
    reference_env.pop("LD_LIBRARY_PATH", None)
    sysroot = subprocess.check_output([*control, "--print", "sysroot"],
                                      env=reference_env, text=True).strip()
    crate = Path(sysroot) / "lib/rustlib/src/rust/library/portable-simd/crates/core_simd"
    if not (crate / "src/lib.rs").is_file():
        raise SystemExit("Install rust-src for the pinned nightly to run this test")
    compiler = args.compiler.resolve(strict=True)
    target = [compiler, f"-Zcodegen-backend={args.backend.resolve(strict=True)}"]
    runner = []
    if args.target:
        host = subprocess.check_output([*control, "-vV"], env=reference_env, text=True, timeout=60)
        arch = TARGETS[args.target]
        native = f"host: {args.target}" in host.splitlines()
        linker = "gcc" if native else arch + "-linux-gnu-gcc"
        flags = ["--target", args.target, "-Clinker=" + linker, "-Clink-arg=-fuse-ld=bfd"]
        control.extend(flags)
        target.extend(flags)
        if not native:
            prefix = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX",
                               os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
            runner = ["qemu-" + arch, "-L", prefix]
    else:
        target.extend(["-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"])
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Include upstream modules unchanged; the other suites require
        # test_helpers and proptest, which rust-src does not vendor.
        suite = root / "portable.rs"
        suite.write_text("#![feature(portable_simd)]\n" + "".join(
            f'#[path={json.dumps(str(crate / "tests" / (name + ".rs")), ensure_ascii=False)}] mod {name};\n'
            for name in SUITES))
        expected = run_tests(control, root, crate, suite, reference_env, runner)
        # Never let a stale reference library satisfy the candidate build.
        (root / "libcore_simd.rlib").unlink()
        (root / "portable").unlink()
        actual = run_tests(target, root, crate, suite, env, runner)
    if expected != actual:
        raise SystemExit("portable SIMD outcomes differ from stock rustc")
    print(json.dumps({"crate": "core_simd", "suites": SUITES, "passed": len(actual)}))


if __name__ == "__main__":
    main()
