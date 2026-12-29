#!/usr/bin/env python3
"""Compare stock rustc at both optimization levels using the exact Rustle ABI test."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

SOURCE = Path(__file__).with_name("test-win64-unwind.rs").resolve()


def failure(result):
    # Select from fixed diagnostics only. Compiler and panic output can
    # contain local paths, environment values, or arbitrary payloads.
    if result.returncode < 0:
        return "signal"
    for abi in ("C-unwind", "win64-unwind"):
        for indirect in ("false", "true"):
            for fail in ("false", "true"):
                case = f"{abi} indirect={indirect} fail={fail}"
                if case.encode() in result.stderr:
                    detail = "cleanup order"
                    if b"left: 1\n" in result.stderr and b"right: 12" in result.stderr:
                        detail = "caller cleanup missing"
                    return f"{case}: {detail}"
    if b"right: 123" in result.stderr:
        return "nested aggregate cleanup order"
    if b"right: Triple(" in result.stderr:
        return "aggregate return"
    if b"right: Some(29)" in result.stderr:
        return "aggregate panic payload"
    if b"right: Some(42)" in result.stderr:
        return "scalar panic payload"
    if b"right: 42" in result.stderr:
        return "scalar return"
    if b"right: 1\n" in result.stderr:
        return "nonvolatile registers"
    return "execution failed"


def run(compiler, folder, env, level):
    binary = folder / f"control-{level}"
    try:
        build = subprocess.run(
            [compiler, "--edition=2024", "-Clinker=gcc", "-Clinker-features=-lld",
             "-Clink-arg=-fuse-ld=bfd", f"-Copt-level={level}", SOURCE, "-o", binary],
            cwd=folder, env=env, capture_output=True, timeout=180,
        )
        if build.returncode:
            return "compilation failed"
        result = subprocess.run([binary], cwd=folder, env=env, capture_output=True, timeout=30)
        return "passed" if result.returncode == 0 else failure(result)
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "launch failed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rustc", type=Path, help="stock nightly rustc binary")
    args = parser.parse_args()
    compiler = args.rustc.absolute()
    env = dict(os.environ, RUST_BACKTRACE="0", RUSTC_BOOTSTRAP="1")
    for name in ("LD_DEBUG", "LD_DEBUG_OUTPUT", "RUSTC_LOG"):
        env.pop(name, None)
    try:
        with tempfile.TemporaryDirectory() as directory:
            results = {f"O{level}": run(compiler, Path(directory), env, level) for level in (0, 3)}
    except OSError:
        raise SystemExit("Unable to prepare stock compiler probe") from None
    print(json.dumps({"probe": "stock-win64-unwind", **results,
                      "discrepancy": results["O0"] != results["O3"]}), flush=True)
    return int(any(value != "passed" for value in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
