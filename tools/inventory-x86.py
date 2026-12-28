#!/usr/bin/env python3
"""List x86 stdarch link names without an explicit Cranelift match arm.

Counts include unstable declarations and merge modules with the same name
under x86 and x86_64. A match arm is not evidence of correct code generation.
Run check-intrinsics.py --verify on a staged compiler to test behavior.
"""
import argparse
from collections import defaultdict
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent


def inventory(sysroot):
    lib = sysroot / "lib/rustlib"
    arch = lib / "src/rust/library/stdarch/crates/core_arch/src"
    backend = lib / "rustc-src/rust/compiler/rustc_codegen_cranelift"
    declarations = defaultdict(set)
    for directory in ("x86", "x86_64"):
        for path in (arch / directory).rglob("*.rs"):
            names = re.findall(r'^\s*#\[link_name = "(llvm\.x86\.[^"]+)"\]',
                               path.read_text(), re.MULTILINE)
            declarations[path.stem].update(names)
    if not all(declarations[key] for key in ("sse2", "avx", "avx512f")):
        raise SystemExit("Missing stdarch sources. Check the pinned rust-src component.")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        dest = root / "src/intrinsics"
        dest.mkdir(parents=True)
        for name in ("llvm.rs", "llvm_x86.rs", "llvm_aarch64.rs"):
            source = backend / "src/intrinsics" / name
            if not source.is_file():
                raise SystemExit("Missing compiler sources. Check the pinned rustc-dev component.")
            shutil.copyfile(source, dest / name)
        runpy.run_path(str(TOOLS / "check-intrinsics.py"))["patch"](root)
        arms = set()
        for line in (dest / "llvm_x86.rs").read_text().splitlines():
            if line.lstrip().startswith(('"llvm.x86.', '| "llvm.x86.')):
                arms.update(re.findall(r'"(llvm\.x86\.[^"]+)"', line.partition("//")[0]))
    return declarations, arms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sysroot", type=Path, help="default to the pinned nightly")
    parser.add_argument("--names", action="store_true", help="include each missing intrinsic")
    args = parser.parse_args()
    sysroot = args.sysroot
    if not sysroot:
        nightly = runpy.run_path(str(TOOLS / "bench-crate.py"))["TOOLCHAIN"]
        sysroot = Path(subprocess.check_output(
            ["rustc", nightly, "--print", "sysroot"], text=True).strip())
    modules, arms = inventory(sysroot)
    names = set().union(*modules.values())
    print(f"{len(names)} distinct declarations, {len(names & arms)} named in match arms, "
          f"{len(names - arms)} missing")
    for module, group in sorted(modules.items()):
        missing = group - arms
        if missing:
            print(f"{module}  {len(missing)}/{len(group)} missing")
            if args.names:
                for name in sorted(missing):
                    print(" ", name)


if __name__ == "__main__":
    main()
