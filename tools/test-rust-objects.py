"""Compare x86-64 ELF object emission for pinned standalone Rust sources.

This does not run upstream FileCheck, link run-make programs, or compare
optimized machine code. Both compilers must emit an object for every case.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
RUNNER = runpy.run_path(str(TOOLS / "test-rust-run-pass.py"))


def options(source):
    year = re.search(rb"^//@\s*edition:\s*(2015|2018|2021|2024)", source, re.M)
    opt = "3" if b"opt-level=3" in source or b" -O" in source else "0"
    args = ["--edition=" + (year[1].decode() if year else "2015"), "-Copt-level=" + opt,
            "--emit=obj", "--crate-name=sample", "-Awarnings", "-o", "sample.o", "-"]
    if b"fn main(" not in source and b"crate_type" not in source:
        args.append("--crate-type=lib")
    if b"-Cdebuginfo=2" in source or b"-C debuginfo=2" in source:
        args.append("-Cdebuginfo=2")
    if b"cmpxchg16b" in source:
        args.append("-Ctarget-feature=+cmpxchg16b")
    return args


def build(command, env, source):
    with tempfile.TemporaryDirectory() as folder:
        try:
            result = subprocess.run([*command, *options(source)], cwd=folder, env=env,
                                    input=source, capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            return "timeout"
        if result.returncode:
            return "compile"
        path = Path(folder) / "sample.o"
        if not path.is_file():
            return "missing"
        with path.open("rb") as stream:
            header = stream.read(64)
        if (len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01"
                or header[16:20] != b"\x01\x00\x3e\x00"):
            return "ELF"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("rustc", type=Path)
    parser.add_argument("backend", type=Path)
    parser.add_argument("-j", type=int, default=2)
    args = parser.parse_args()
    cases = (TOOLS / "rust-object-cases.txt").read_text().splitlines()
    if len(cases) != 1231 or cases != sorted(set(cases)):
        raise SystemExit("Unexpected object case inventory")
    sources = RUNNER["extract_sources"](args.archive, cases)
    compiler = args.rustc.resolve(strict=True)
    backend = args.backend.resolve(strict=True)
    control = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "LD_DEBUG", "LD_LIBRARY_PATH"))}
    control["RUSTC_BOOTSTRAP"] = "1"
    host = compiler.parent.parent
    libs = [host / "lib", host / "lib/rustlib/x86_64-unknown-linux-gnu/lib"]
    staged = dict(control, LD_LIBRARY_PATH=os.pathsep.join(map(str, libs)))

    def compare(name):
        for label, cmd, env in (
            ("nightly", ["rustc", RUNNER["AUDIT"]["NIGHTLY"]], control),
            ("staged", [compiler, f"-Zcodegen-backend={backend}"], staged),
        ):
            error = build(cmd, env, sources[name])
            if error:
                return f"{name} {label} {error}"
        return None

    with ThreadPoolExecutor(max_workers=args.j) as pool:
        failures = [result for result in pool.map(compare, cases) if result]
    print(json.dumps(dict(cases=Counter(name.split("/")[0] for name in cases),
                          passed=len(cases) - len(failures), failures=failures)))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
