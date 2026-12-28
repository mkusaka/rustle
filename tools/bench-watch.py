#!/usr/bin/env python3
"""Alternate real edits between cargo run and a single Rustle watch --run process."""
import argparse
import json
import math
import os
from pathlib import Path
import queue
import signal
import statistics
import subprocess
import tempfile
import threading
import time

from bench import BRIDGE, NATIVE, NIGHTLY, ROOT, cases

FLAGS = ["--offline", "--locked", "--quiet", "--target", "x86_64-unknown-linux-gnu"]


def package(root, env):
    (root / "src").mkdir(parents=True)
    (root / "target").mkdir()
    (root / "Cargo.toml").write_text(
        '[package]\nname="watchbench"\nversion="0.0.0"\nedition="2021"\n')
    path = root / "src/main.rs"
    path.touch()
    # No incidental lockfile creation event during the first generation.
    result = subprocess.run(["cargo", NIGHTLY, "generate-lockfile", "--offline"],
                            cwd=root, env=env, capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError("could not create isolated benchmark package")
    return path


def read_events(stream, events):
    with stream:
        for line in stream:
            events.put((time.monotonic_ns(), line))
    events.put((time.monotonic_ns(), None))


def generation(events, expected):
    deadline = time.monotonic() + 60
    traces = []
    while True:
        try:
            finished, line = events.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise RuntimeError("watch did not report an exit status in time") from None
        if line is None or line.startswith("error"):
            raise RuntimeError("watch terminated or compilation failed")
        if line.startswith("rustle: {"):
            traces.append(json.loads(line[8:]))
        if line.startswith("rustle: cargo run "):
            if line.strip() != f"rustle: cargo run exit status: {expected}, waiting for edits":
                raise RuntimeError("watch produced the wrong exit status")
            if len(traces) != 1 or not traces[0].get("direct_mir"):
                raise RuntimeError("expected one direct MIR generation per edit")
            return finished, traces[0]


def measure(root, args):
    env = {k: v for k, v in os.environ.items()
           if k not in ("RUSTC", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "RUSTFLAGS",
                        "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR")
           and (not k.startswith("RUSTLE_") or k in ("RUSTLE_BACKEND", "RUSTLE_MIR_ADAPTER"))}
    env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_DEV_PANIC="abort")
    watch_env = dict(env, RUSTLE_ENGINE="direct", RUSTLE_MODE="daemon", RUSTLE_TRACE="1",
                     RUSTLE_SOCKET=str(root / "ipc/d"))
    llvm_env = dict(env, RUSTFLAGS="-Clink-arg=-nostartfiles")
    files = {m: package(root / m, env) for m in ("llvm", "watch")}
    samples = {m: [] for m in files}
    changes = list(cases(args.functions))
    events = queue.Queue()
    watcher = None
    traces = []
    try:
        for index in range(args.n + 2):
            body, expected = changes[index % 2]
            for mode in (("watch", "llvm") if index % 2 else ("llvm", "watch")):
                source = (NATIVE if mode == "llvm" else BRIDGE) + body
                start = time.monotonic_ns()
                files[mode].write_text(source)
                if mode == "llvm":
                    result = subprocess.run(["cargo", NIGHTLY, "run", *FLAGS], cwd=root / mode,
                                            env=llvm_env, capture_output=True, timeout=60)
                    finished = time.monotonic_ns()
                    if result.returncode != expected or b"error:" in result.stderr:
                        raise RuntimeError("unexpected LLVM execution result")
                else:
                    if watcher is None:
                        watcher = subprocess.Popen(
                            ["cargo", NIGHTLY, "rustle", "watch", "--run", *FLAGS],
                            cwd=root / mode, env=watch_env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
                        reader = threading.Thread(target=read_events, args=(watcher.stderr, events),
                                                  daemon=True)
                        reader.start()
                    finished, trace = generation(events, expected)
                    if trace["generation"] != index + 1 or finished <= start:
                        raise RuntimeError("missed or duplicate watch generation")
                    if index >= 2:
                        if (trace["link"] != "incremental" or trace["publish"] != "patch"
                                or trace["sent"] != 1 or trace["reused"] != args.functions - 1
                                or not trace["synced"] or trace["mir_changes"] != 1):
                            raise RuntimeError("expected one MIR change and one synced ELF update")
                        traces.append(trace)
                if index >= 2:
                    samples[mode].append((finished - start) / 1e6)
    finally:
        if watcher:
            if watcher.poll() is None:
                os.killpg(watcher.pid, signal.SIGINT)
            try:
                watcher.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(watcher.pid, signal.SIGKILL)
                watcher.wait(timeout=10)
            reader.join(timeout=2)
            subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"], env=watch_env,
                           capture_output=True, timeout=10)

    for mode, times in samples.items():
        print(json.dumps(dict(
            mode=mode, functions=args.functions, samples=len(times),
            median_ms=round(statistics.median(times), 2),
            p95_ms=round(sorted(times)[math.ceil(.95 * len(times)) - 1], 2),
            patch_count=len(traces) if mode == "watch" else 0,
            quick_patch_count=sum(t["kept_patch"] for t in traces) if mode == "watch" else 0,
            **({"times_ms": times} if args.raw else {}))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=30)
    parser.add_argument("--functions", type=int, default=2)
    parser.add_argument("--raw", action="store_true")
    args = parser.parse_args()
    if args.n < 1 or args.functions < 2:
        parser.error("expected a positive sample count and at least two functions")
    with tempfile.TemporaryDirectory() as folder:
        measure(Path(folder), args)
