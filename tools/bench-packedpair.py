#!/usr/bin/env python3
"""Compare CPU and wall time for a deterministic slice of memchr's packed-pair tests."""
import argparse
import json
import os
from pathlib import Path
import platform
import resource
import runpy
import statistics
import subprocess
import tarfile
import tempfile
import time

TOOLS = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(TOOLS / "verify-cranelift.py"))
environment = runpy.run_path(str(TOOLS / "check-portable-edits.py"))["environment"]
# Only the generator and library are needed. Avoid the QuickCheck dependency
# and libtest harness, which would run unrelated tests in parallel.
MANIFEST = """[package]
name = "packedpair"
version = "0.0.0"
edition = "2021"

[features]
default = ["std"]
std = ["alloc"]
alloc = []

[profile.test]
opt-level = 3
debug = 0
incremental = false
debug-assertions = true
overflow-checks = true
"""
DRIVER = """
mod fixture {
    include!("tests/packedpair.rs");

    pub(super) fn run() {
        use crate::arch::all::packedpair::Finder;
        assert!(cfg!(debug_assertions));
        let mut cases = 0usize;
        let mut checked = 0usize;
        let mut bytes = 0usize;
        let mut positions = 0usize;
        for seed in SEEDS {
            for t in seed.generate().take(120_000) {
                cases += 1;
                bytes += std::hint::black_box(&t).haystack.len();
                if let Some(finder) = Finder::new(&t.needle) {
                    let found = finder.find_prefilter(&t.haystack);
                    assert_eq!(found, t.fwd);
                    checked += 1;
                    positions += found.map_or(0, |p| p + 1);
                }
            }
        }
        let avx2 = std::is_x86_feature_detected!("avx2");
        std::println!("{cases} {bytes} {checked} {positions} {avx2}");
    }
}
fn main() { fixture::run() }
"""


def fixture(root, archive):
    with tarfile.open(archive) as data:
        data.extractall(root, filter="data")
    src = root / archive.stem / "src"
    src.rename(root / "src")
    main = root / "src/main.rs"
    (root / "src/lib.rs").rename(main)
    with main.open("a") as out:
        out.write(DRIVER)
    (root / "Cargo.toml").write_text(MANIFEST)
    (root / "Cargo.lock").write_text(
        'version = 4\n[[package]]\nname = "packedpair"\nversion = "0.0.0"\n')


def build(root, host, portable):
    args = ["build", "--profile", "test", "--message-format=json"]
    env = environment(host, portable, False)
    env.update(CI="1", AUDIT_CARGO=str(host / "bin/cargo"), CARGO_INCREMENTAL="0",
               CARGO_TARGET_DIR=str(root / "rustle"))
    control = {k: v for k, v in os.environ.items() if not k.startswith(
        ("CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_ENCODED_", "RUSTC", "RUSTLE_", "RUSTDOC", "RUSTFLAGS"))}
    control.update(CARGO_INCREMENTAL="0", CARGO_TARGET_DIR=str(root / "llvm"))
    result = subprocess.run(["cargo", AUDIT["NIGHTLY"], *args, "--offline", "--locked"],
                            cwd=root, env=control, text=True, capture_output=True, timeout=400)
    if result.returncode:
        raise SystemExit("stock nightly control failed")
    stdout, audit = AUDIT["run"](root, env, args, strict=True)
    if not audit["cranelift_items"]:
        raise SystemExit("expected Cranelift code generation")
    binaries = {}
    for label, output in (("llvm", result.stdout), ("rustle", stdout)):
        for line in output.splitlines():
            msg = json.loads(line)
            if msg["reason"] != "compiler-artifact" or not msg.get("executable"):
                continue
            binary = Path(msg["executable"])
            profile = msg["profile"]
            if (msg["fresh"] or label in binaries or not binary.is_relative_to(root / label)
                    or profile["opt_level"] != "3" or profile["debuginfo"] not in (None, 0)
                    or not profile["debug_assertions"] or not profile["overflow_checks"]):
                raise SystemExit("unexpected build profile or artifact")
            binaries[label] = binary
        if label not in binaries:
            raise SystemExit("missing benchmark executable")
    return binaries, audit


def cpu():
    times = resource.getrusage(resource.RUSAGE_CHILDREN)
    return times.ru_utime + times.ru_stime


def measure(binaries, samples):
    rows = {name: [] for name in binaries}
    expected = None
    for i in range(samples):
        for name in (reversed(binaries) if i % 2 else binaries):
            start_cpu = cpu()
            start = time.monotonic()
            result = subprocess.run([binaries[name]], text=True, capture_output=True, timeout=300)
            wall = time.monotonic() - start
            elapsed = cpu() - start_cpu
            fields = result.stdout.split()
            if (result.returncode or len(fields) != 5
                    or fields[:4] != ["600000", "26951085", "600000", "11990125"]
                    or fields[4] not in ("true", "false")):
                raise SystemExit("invalid packed-pair result")
            if expected is not None and fields != expected:
                raise SystemExit("packed-pair checksum or CPU feature mismatch")
            expected = fields
            rows[name].append(dict(cpu_ms=round(elapsed * 1000, 3), wall_ms=round(wall * 1000, 3)))
    medians = {k: {unit: round(statistics.median(r[unit] for r in runs), 3)
                   for unit in ("cpu_ms", "wall_ms")} for k, runs in rows.items()}
    return dict(samples=rows, median=medians, cases=int(expected[0]), bytes=int(expected[1]),
                checked=int(expected[2]), position_sum=int(expected[3]), avx2=expected[4] == "true")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=TOOLS.parent / "target/host")
    parser.add_argument("--portable", type=Path, default=TOOLS.parent / "target/portable")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--samples", type=int, default=4, help="even number of runs per compiler")
    opts = parser.parse_args()
    if opts.samples < 2 or opts.samples % 2:
        parser.error("--samples must be positive and even")
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        parser.error("requires x86-64 Linux")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        try:
            archive = AUDIT["BENCH"]["package"]("memchr", root, dict(os.environ), opts.fetch)
            fixture(root, archive)
            binaries, audit = build(root, opts.host.resolve(), opts.portable.resolve())
            print(json.dumps(dict(package=archive.stem, **audit, **measure(binaries, opts.samples))))
        except (OSError, subprocess.SubprocessError, tarfile.TarError) as error:
            parser.exit(1, f"packed-pair benchmark failed ({type(error).__name__})\n")
        except RuntimeError as error:
            parser.exit(1, f"{error}\n")
