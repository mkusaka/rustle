#!/usr/bin/env python3
"""Compare unmodified Rust library test targets with the pinned nightly."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]
SUITES = ("coretests", "alloctests")


def outcomes(text):
    rows = sorted(re.findall(r"^test (.+) \.\.\. (ok|ignored|FAILED)", text, re.M))
    audit["require"](rows and "test result: ok." in text, "incomplete test results")
    return rows


def compare(host, product, suites):
    nightly = audit["NIGHTLY"]
    sysroot = subprocess.check_output(["rustc", nightly, "--print", "sysroot"], text=True).strip()
    library = Path(sysroot) / "lib/rustlib/src/rust/library"
    # Without this specialization an unoptimized comparison may attempt
    # to visit usize::MAX unit elements. Keep all six such tests enabled.
    if "coretests" in suites:
        manifest = json.loads((product / "sysroot/rustle-sysroot.json").read_text())
        audit["require"](manifest.get("unit_bytewise_eq") is True,
                         "rebuild the Rustle sysroot with unit slice support")
    env = environment(host, product, False)
    env.update(AUDIT_CARGO=str(host / "bin/cargo"), CARGO_INCREMENTAL="0",
               RUSTC_BOOTSTRAP="1", RUST_TEST_THREADS="2")
    control = {k: v for k, v in os.environ.items() if not k.startswith(
        ("RUSTC", "RUSTLE_", "RUSTDOC", "CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_ENCODED_"))
        and k not in ("RUSTFLAGS", "CARGO_TARGET_DIR")}
    # rust-src documents that the maximal unit-slice tests require
    # optimization in the stock compiler.
    control.update(RUSTC_BOOTSTRAP="1", RUST_TEST_THREADS="2", CARGO_PROFILE_TEST_OPT_LEVEL="1")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in suites:
            shutil.copytree(library / name, root / name)
        (root / ".cargo").mkdir()
        (root / ".cargo/config.toml").write_text(
            '[source.crates-io]\nreplace-with = "vendor"\n[source.vendor]\ndirectory = '
            + json.dumps(str(library / "vendor")) + '\n')
        (root / "Cargo.toml").write_text(
            '[workspace]\nmembers = ' + json.dumps(suites) + '\nresolver = "3"\n'
            '[profile.dev]\ndebug = 0\nincremental = false\ncodegen-units = 16\n')
        cargo = ["cargo", nightly]
        subprocess.run([*cargo, "generate-lockfile", "--offline"], cwd=root, env=control,
                       capture_output=True, check=True, timeout=60)
        for name in suites:
            args = ["test", "-p", name, "--test", name]
            with tempfile.TemporaryDirectory() as output:
                reference = subprocess.run(
                    [*cargo, *args, "--target", audit["BENCH"]["TARGET"], "--offline", "--locked"],
                    env=dict(control, CARGO_TARGET_DIR=output, CARGO_BUILD_BUILD_DIR=output),
                    cwd=root, capture_output=True, text=True, timeout=1200)
            audit["require"](reference.returncode == 0, f"{name} LLVM control failed")
            stdout, row = audit["run"](root, env, args, strict=True, timeout=3600)
            expected = outcomes(reference.stdout)
            audit["require"](expected == outcomes(stdout), f"{name} results differ from LLVM")
            print(json.dumps(dict(suite=name, passed=expected_count(expected, "ok"),
                                  ignored=expected_count(expected, "ignored"), **row)), flush=True)


def expected_count(rows, status):
    return sum(result == status for _, result in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--suite", choices=SUITES, action="append")
    opts = parser.parse_args()
    compare(opts.host.resolve(strict=True), opts.portable.resolve(strict=True), opts.suite or SUITES)
