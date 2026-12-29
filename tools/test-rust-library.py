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
import tomllib

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]
DEFAULT_SUITES = ("coretests", "alloctests")
SUITES = (*DEFAULT_SUITES, "stdtests")


def std_tests(library, dest):
    # Keep discovery of standalone tests and upstream's explicit nested
    # targets, including the separate process test with its own main.
    src = library / "std"
    manifest = tomllib.loads((src / "Cargo.toml").read_text())
    shutil.copytree(src / "tests", dest / "tests")
    lines = ['[package]', 'name = "stdtests"', 'version = "0.0.0"',
             'edition = ' + json.dumps(manifest["package"]["edition"]), '[dev-dependencies]']
    for name in ("rand", "rand_xorshift"):
        spec = manifest["dev-dependencies"][name]
        value = ("{ " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in spec.items()) + " }"
                 if isinstance(spec, dict) else json.dumps(spec))
        lines.append(f"{name} = {value}")
    for target in manifest["test"]:
        lines.append("[[test]]")
        lines.extend(f"{k} = {json.dumps(v)}" for k, v in target.items())
    (dest / "Cargo.toml").write_text("\n".join(lines) + "\n")


def outcomes(text):
    rows = sorted(re.findall(r"^test (.+) \.\.\. (ok|ignored|FAILED)", text, re.M))
    totals = re.findall(r"^test result: ok\. (\d+) passed; 0 failed; (\d+) ignored;", text, re.M)
    audit["require"](rows and totals and all(
        expected_count(rows, status) == sum(int(pair[i]) for pair in totals)
        for i, status in enumerate(("ok", "ignored"))), "incomplete test results")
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
    # The upstream sort tests otherwise reseed every ten seconds. Both
    # compilers must see the same inputs even across lengthy clean builds.
    seed = int(os.getenv("OVERRIDE_SEED", "20261113"))
    if not 0 <= seed < 2**64:
        raise ValueError("OVERRIDE_SEED must fit in a u64")
    env["OVERRIDE_SEED"] = control["OVERRIDE_SEED"] = str(seed)
    # rust-src documents that the maximal unit-slice tests require
    # optimization in the stock compiler.
    control.update(RUSTC_BOOTSTRAP="1", RUST_TEST_THREADS="2", CARGO_PROFILE_TEST_OPT_LEVEL="1")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in suites:
            if name == "stdtests":
                std_tests(library, root / name)
                # Keep the ignored upstream test intact and distinguish our
                # synchronization-based check from the upstream totals.
                shutil.copy(ROOT / "tools/test-std-oneshot.rs", root / name / "tests/rustle_oneshot.rs")
            else:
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
            args = ["test", "-p", name] + (["--tests"] if name == "stdtests" else ["--test", name])
            # Pinned std/tests/sync uses std::sync::poison without declaring
            # its gate. Restrict it to tests so no_std dependencies still build.
            flags = ({"RUSTFLAGS": "-Zcrate-attr=cfg_attr(test,feature(sync_poison_mod))"}
                     if name == "stdtests" else {})
            with tempfile.TemporaryDirectory() as output:
                reference = subprocess.run(
                    [*cargo, *args, "--target", audit["BENCH"]["TARGET"], "--offline", "--locked"],
                    env=dict(control, RUSTFLAGS=(flags.get("RUSTFLAGS", "") + " -Zcodegen-backend=llvm").strip(),
                             CARGO_TARGET_DIR=output, CARGO_BUILD_BUILD_DIR=output),
                    cwd=root, capture_output=True, text=True, timeout=1200)
            if reference.returncode:
                if not control.get("CI"):
                    print(reference.stderr[-3000:])
                raise RuntimeError(f"{name} LLVM control failed " + audit["failure_summary"](reference))
            expected = outcomes(reference.stdout)
            stdout, row = audit["run"](
                root, dict(env, **flags), args, strict=True, timeout=3600, reference=expected)
            if name == "stdtests":
                marker = "Test pipe_subprocess.rs success"
                audit["require"](marker in reference.stdout and marker in stdout, "missing pipe test")
            audit["require"](expected == outcomes(stdout), f"{name} results differ from LLVM")
            if name == "stdtests":
                probe = ("rustle_oneshot_timeout_then_send", "ok")
                audit["require"](expected.count(probe) == 1, "missing oneshot timeout probe")
                expected.remove(probe)
                row["oneshot_timeout_then_send"] = True
            print(json.dumps(dict(suite=name, seed=seed, passed=expected_count(expected, "ok"),
                                  ignored=expected_count(expected, "ignored"), **row)), flush=True)


def expected_count(rows, status):
    return sum(result == status for _, result in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--suite", choices=SUITES, action="append")
    opts = parser.parse_args()
    compare(opts.host.resolve(strict=True), opts.portable.resolve(strict=True), opts.suite or DEFAULT_SUITES)
