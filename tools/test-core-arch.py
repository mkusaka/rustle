"""Compare Rust's core_arch behavior on x86-64 GNU/Linux with a pinned LLVM control."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import resource
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
suite = runpy.run_path(str(ROOT / "tools/test-rust-library.py"))
audit = suite["audit"]
require = audit["require"]
TARGET = audit["BENCH"]["TARGET"]
NIGHTLY = audit["NIGHTLY"]
MEMBERS = ["core_arch", "assert-instr-macro", "simd-test-macro", "stdarch-test"]
ARGS = ["test", "-p", "core_arch", "--lib", "-j2", "--", "--test-threads=2",
        "-Zunstable-options", "--format=json", "--show-output"]


def prepare(root, crates):
    for name in MEMBERS:
        shutil.copytree(crates / name, root / name)
    # Only the Windows and Wasm helpers need cc and wasmprinter. Keep
    # upstream Rust sources intact and resolve the Linux dependency set.
    manifest = root / "stdarch-test/Cargo.toml"
    linux, marker, other = manifest.read_text().partition("[target.'cfg(windows)'.dependencies]")
    require(marker and other.count("[target.") == 1 and "wasmprinter" in other,
            "unexpected pinned stdarch-test manifest")
    _, features, defaults = other.partition("[features]")
    manifest.write_text(linux + features + defaults)
    (root / "Cargo.toml").write_text(
        f'[workspace]\nmembers={json.dumps(MEMBERS)}\nresolver="3"\n')
    shutil.copyfile(ROOT / "tools/core-arch.lock", root / "Cargo.lock")


def settings(env, output):
    clean = {k: v for k, v in env.items() if not k.startswith(("STDARCH_", "RUST_TEST_"))}
    return dict(clean, TARGET=TARGET, RUSTC_BOOTSTRAP="1", STDARCH_DISABLE_ASSERT_INSTR="1",
                CARGO_INCREMENTAL="0", CARGO_PROFILE_TEST_DEBUG="0", CARGO_PROFILE_DEV_DEBUG="0",
                CARGO_TARGET_DIR=str(output), CARGO_BUILD_BUILD_DIR=str(output))


def outcomes(text):
    started = set()
    rows = {}
    size = summary = None
    for line in text.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        state = event["event"]
        if event["type"] == "suite":
            if state == "started":
                require(size is None, "duplicate core_arch suite")
                size = event["test_count"]
            else:
                require(summary is None and state == "ok", "unexpected core_arch summary")
                summary = event
            continue
        require(event["type"] == "test" and size and summary is None,
                "unexpected core_arch test event")
        name = event["name"]
        if state == "started":
            require(name not in started, "duplicate core_arch test start")
            started.add(name)
            continue
        require(name in started and name not in rows and state in ("ok", "ignored"),
                "unexpected core_arch test outcome")
        # The upstream simd_test macro returns successfully when the CPU
        # lacks an instruction set. Do not count such tests as executed.
        if state == "ok" and "due to missing target features:" in event.get("stdout", ""):
            state = "cpu_skipped"
        rows[name] = state
    require(summary and size == len(rows) == len(started) and size > 0
            and summary["failed"] == summary["filtered_out"] == summary["measured"] == 0
            and summary["ignored"] == list(rows.values()).count("ignored")
            and summary["passed"] == size - summary["ignored"]
            and "ok" in rows.values(), "incomplete core_arch results")
    return rows


def compare(host, product, fetch):
    control = {k: v for k, v in os.environ.items() if not k.startswith(
        ("RUSTC", "RUSTDOC", "RUSTLE_", "CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_ENCODED_"))
        and k not in ("RUSTFLAGS", "CARGO_TARGET_DIR", "LD_DEBUG", "LD_DEBUG_OUTPUT")}
    stock = subprocess.run(["rustc", NIGHTLY, "--print", "sysroot"], env=control,
                           capture_output=True, text=True, check=True, timeout=60)
    crates = Path(stock.stdout.strip()) / "lib/rustlib/src/rust/library/stdarch/crates"
    env = suite["environment"](host, product, False)
    env.update(AUDIT_CARGO=str(host / "bin/cargo"), CI="1")
    cargo = ["cargo", NIGHTLY]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        prepare(root, crates)
        if fetch:
            subprocess.run([*cargo, "fetch", "--locked", "--target", TARGET], cwd=root,
                           env=control, check=True, capture_output=True, timeout=300)
        reference = subprocess.run(
            [*cargo, "test", "--offline", "--locked", *ARGS[1:]], cwd=root,
            env=settings(control, root / "control"), capture_output=True, text=True, timeout=1800)
        if reference.returncode:
            raise RuntimeError("core_arch LLVM control failed " + audit["failure_summary"](reference))
        expected = outcomes(reference.stdout)
        stdout, row = audit["run"](root, settings(env, root / "native"), ARGS, strict=True,
                                   timeout=3600, reference=expected.items())
        require(row["cranelift_items"] > 0, "no Cranelift items observed")
        require(outcomes(stdout) == expected, "core_arch test names or outcomes differ from LLVM")
    counts = Counter(expected.values())
    print(json.dumps(dict(suite="core_arch", passed=counts["ok"], ignored=counts["ignored"],
                          cpu_skipped=counts["cpu_skipped"], **row)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--fetch", action="store_true", help="fetch pinned dependencies before offline tests")
    opts = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        compare(opts.host.resolve(strict=True), opts.portable.resolve(strict=True), opts.fetch)
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError):
        raise SystemExit("core_arch setup, command or result decoding failed") from None
