#!/usr/bin/env python3
"""Compare stock Cargo and Rustle on unchanged, checksum-pinned crates.io packages.

Each mode builds its own extracted project once. Subsequent invocations alternate
order on warm targets. By default all artifacts must be fresh. With --dirty we
touch the top-level source before every measured launch and verify Cargo actually
rebuilt that target. Source bytes never change, so this measures rebuilding after
a timestamp change, not the cost of replacing machine code after a semantic edit.
Compilation counts come from the initial clean invocation. Cargo can replay
previous compiler stderr for dependencies that are already up to date.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN = "+nightly-2026-11-13"
TARGET = "x86_64-unknown-linux-gnu"
# Keep dependencies and published lockfiles intact; each mode gets a separate copy.
PACKAGES = {
    "autocfg": ("1.5.0", "c08606f8c3cbf4ce6ec8e28fb0014a2c086708fe954eaa885384a6165172e7e8",
                [["run", "--example", "versions"], ["test", "--lib"]]),
    "cfg-if": ("1.0.5", "4e7648175b45a9a48536d676f68d918270699102aa8dab5496df06904c914600",
               [["test", "--test", "xcrate"]]),
    "rustfilt": ("0.2.2", "228d13b9530bb2e6304830fe00ed7e9477762d8ee4c1ed1938699a4f9e031d15",
                 [["run"]]),
    "shlex": ("2.0.1", "f8fadd59c855ef2080decdef8ff161eb6661b86933c9d82e5ba29dc602a55aba",
              [["test", "--lib"]]),
}


def invoke(cwd, command, env, label, data=b""):
    start = time.monotonic_ns()
    process = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                             timeout=240, input=data)
    elapsed = (time.monotonic_ns() - start) / 1e6
    if process.returncode:
        raise RuntimeError(f"{label} failed with status {process.returncode}")
    return process, elapsed


def package(name, root, env, fetch, *, cargo=("cargo", TOOLCHAIN), target=TARGET):
    version, checksum, _ = PACKAGES[name]
    crate = f"{name}-{version}"
    cache = Path(env.get("CARGO_HOME", Path.home() / ".cargo")) / "registry/cache"

    def lookup():
        return next((path for path in cache.glob(f"*/{crate}.crate")
                     if hashlib.sha256(path.read_bytes()).hexdigest() == checksum), None)

    archive = lookup()
    if not archive and fetch:
        invoke(root, [*cargo, "info", f"{name}@{version}"], env, f"fetch {crate}")
        archive = lookup()
    if not archive:
        raise RuntimeError(f"no matching archive for {crate}; pass --fetch to populate Cargo's cache")
    if fetch:
        with tarfile.open(archive) as data:
            data.extractall(root, filter="data")
        invoke(root / crate, [*cargo, "fetch", "--locked", "--target", target],
               env, f"fetch {crate} dependencies")
    return archive


def source_path(root, args):
    if "--example" in args:
        return root / "examples" / (args[-1] + ".rs")
    if "--test" in args:
        return root / "tests" / (args[-1] + ".rs")
    return root / "src" / ("main.rs" if args[0] == "run" else "lib.rs")


def sample(root, env, args, mode, cold, dirty):
    command = ["cargo", TOOLCHAIN]
    if mode == "hosted":
        command.append("rustle")
        env = dict(env, RUSTLE_ENGINE="hosted")
    command += [*args, "--target", TARGET, "--offline", "--locked", "--quiet", "--message-format=json"]
    data = b"_ZN3foo3barE\n" if root.name.startswith("rustfilt-") else b""
    touched = None
    if dirty and not cold:
        touched = source_path(root, args).resolve()
        os.utime(touched)
    result, elapsed = invoke(root, command, env, f"{mode} {' '.join(args)}", data)
    # Cargo can replay compiler stderr from a previous invocation. Check its
    # artifact events so an unnoticed recompilation never counts as fresh.
    artifacts = []
    lines = []
    for line in result.stdout.splitlines(keepends=True):
        if line.startswith(b'{"reason":'):
            event = json.loads(line)
            if event["reason"] == "compiler-artifact":
                artifacts.append((Path(event["target"]["src_path"]), event["fresh"]))
        else:
            lines.append(line)
    label = f"{root.name} {mode} {' '.join(args)}"
    if not artifacts:
        raise RuntimeError(f"{label}: missing Cargo artifact events")
    if touched is not None:
        if not any(path.resolve() == touched and not fresh for path, fresh in artifacts):
            raise RuntimeError(f"{label}: Cargo skipped the touched target")
    elif unexpected := sum(fresh == cold for _, fresh in artifacts):
        reason = ("already fresh during a clean build" if cold else
                  "rebuilt during a fresh run (keep the CLI, backend, adapter and driver unchanged)")
        raise RuntimeError(f"{label}: {unexpected}/{len(artifacts)} artifacts {reason}")
    stdout = b"".join(lines)
    traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
              if line.startswith(b"rustle: {")]
    if mode == "hosted" and cold and (not traces or not all(t.get("hosted") for t in traces)):
        raise RuntimeError("hosted code generation was not observed")
    if args[0] == "test":
        summary = re.findall(rb"test result: ok\. (\d+) passed; 0 failed; (\d+) ignored;",
                             stdout)
        if not summary or not sum(int(row[0]) for row in summary):
            raise RuntimeError("missing libtest results")
        output = summary
    else:
        output = stdout
        if data and output != b"foo::bar\n":
            raise RuntimeError("invalid demangled output")
        if not output:
            raise RuntimeError("missing example output")
    return output, elapsed, traces, sum(not fresh for _, fresh in artifacts)


def measure(root, archive, args, env, count, dirty):
    modes = ["llvm", "hosted"]
    paths = {}
    records = {}
    for mode in modes:
        with tarfile.open(archive) as data:
            data.extractall(root / mode, filter="data")
        src = root / mode / archive.stem
        # autocfg's example expects a writable directory named target.
        (src / "target").mkdir()
        paths[mode] = src
        records[mode] = dict(package=archive.stem, command=" ".join(args), mode=mode, times=[])
    reference = None
    for i in range(count + 1):
        for mode in modes:
            record = records[mode]
            output, elapsed, traces, rebuilt = sample(paths[mode], env, args, mode, i == 0, dirty)
            if reference is None:
                reference = output
            if output != reference:
                raise RuntimeError(f"result mismatch on {archive.stem}")
            if i == 0:
                record.update(clean_ms=round(elapsed, 2), hosted_units=len(traces),
                              llvm_items=sum(t["llvm_items"] for t in traces) if traces else None,
                              rattle_functions=sum(t["rattle_functions"] for t in traces))
                if args[0] == "test":
                    record.update(passed=sum(int(row[0]) for row in output),
                                  ignored=sum(int(row[1]) for row in output))
                else:
                    record["stdout_sha256"] = hashlib.sha256(output).hexdigest()
            else:
                record["times"].append(elapsed)
                if dirty:
                    record["rebuilt_artifacts"] = record.get("rebuilt_artifacts", 0) + rebuilt
        modes.reverse()
    for record in records.values():
        times = record.pop("times")
        kind = "dirty" if dirty else "fresh"
        record["samples"] = len(times)
        record[kind + "_ms"] = round(statistics.median(times), 2)
        record[kind + "_p95_ms"] = round(sorted(times)[math.ceil(.95 * count) - 1], 2)
        print(json.dumps(record), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=30, help="measured repetitions after each cold run")
    parser.add_argument("--dirty", action="store_true",
                        help="touch source timestamps in temporary copies to force a Cargo rebuild")
    parser.add_argument("--fetch", action="store_true", help="populate Cargo cache before offline runs")
    parser.add_argument("--package", choices=PACKAGES, action="append")
    options = parser.parse_args()
    if options.n < 1:
        parser.error("expected a positive sample count")
    env = {k: v for k, v in os.environ.items()
           if k not in ("RUSTC", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "RUSTFLAGS",
                        "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR",
                        "CARGO_BUILD_BUILD_DIR")
           and (not k.startswith("RUSTLE_") or k in ("RUSTLE_BACKEND", "RUSTLE_MIR_ADAPTER"))}
    env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
               RUSTLE_TRACE="1")
    for name in options.package or PACKAGES:
        with tempfile.TemporaryDirectory() as folder:
            archive = package(name, Path(folder), env, options.fetch)
            for i, args in enumerate(PACKAGES[name][2]):
                measure(Path(folder) / str(i), archive, args, env, options.n, options.dirty)
