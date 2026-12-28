#!/usr/bin/env python3
"""Measure type-size dictionaries vs monomorphization with actual Cargo builds."""
import argparse
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from bench import BRIDGE, NIGHTLY, ROOT

CODE = """
#[inline(never)]
fn mix<T>(x: u8) -> u8 { x ^ const { core::mem::size_of::<T>() as u8 } }

pub fn entry() -> u8 {
    mix::<u8>(mix::<u16>(mix::<u32>(mix::<u64>(SEED))))
}
"""


def trial(directory, share, count, release):
    directory.mkdir()
    (directory / "Cargo.toml").write_text(
        '[package]\nname="genericbench"\nversion="0.0.0"\nedition="2021"\n')
    (directory / "src").mkdir()
    env = dict(os.environ, RUSTLE_SHARE_GENERICS=str(int(share)), RUSTLE_TRACE="1",
               RUSTLE_MODE="oneshot", RUSTLE_ENGINE="direct",
               PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"])
    cmd = ["cargo", NIGHTLY, "rustle", "build", "--offline", "--quiet", "--message-format=json"]
    if release:
        cmd.append("--release")
    edits, runs, fresh = [], [], []
    for i in range(count + 2):
        seed = 37 + i % 2
        (directory / "src/main.rs").write_text(BRIDGE + CODE.replace("SEED", str(seed)))
        yield
        start = time.perf_counter_ns()
        result = subprocess.run(cmd, cwd=directory, env=env, capture_output=True, text=True, timeout=60)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if result.returncode:
            raise RuntimeError(result.stderr)
        path = next(Path(a["executable"]) for a in map(json.loads, result.stdout.splitlines())
                    if a.get("executable"))
        stats, = [json.loads(line[8:]) for line in result.stderr.splitlines()
                  if line.startswith("rustle: {")]
        if stats["compiled"] != (2 if share else 5) or ("o3" in stats) != release:
            raise RuntimeError("unexpected compilation mode or body count")
        if i == 0:
            clean = elapsed
        if i < 2:
            continue
        edits.append(elapsed)
        start = time.perf_counter_ns()
        proc = subprocess.run([path], cwd=directory, timeout=5, capture_output=True)
        runs.append((time.perf_counter_ns() - start) / 1e6)
        if proc.returncode != seed ^ 15:
            raise RuntimeError("incorrect program result")
        start = time.perf_counter_ns()
        repeat = subprocess.run(cmd, cwd=directory, env=env, capture_output=True, text=True,
                                check=True, timeout=60)
        fresh.append((time.perf_counter_ns() - start) / 1e6)
        if not any(a.get("fresh") and a.get("executable") for a in map(json.loads, repeat.stdout.splitlines())):
            raise RuntimeError("unexpected rebuild")
    print(json.dumps(dict(profile="release" if release else "dev", shared=share,
                          functions=stats["compiled"], samples=count, clean_ms=round(clean, 2),
                          edit_ms=round(statistics.median(edits), 2),
                          p95_ms=round(sorted(edits)[math.ceil(0.95 * count) - 1], 2),
                          fresh_ms=round(statistics.median(fresh), 2),
                          launch_us=round(statistics.median(runs)*1000, 1), elf_bytes=path.stat().st_size,
                          o3=stats.get("o3"))), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", type=int, default=30)
    args = parser.parse_args()
    if args.n <= 0:
        parser.error("sample count must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        modes = [trial(Path(tmp) / str(i), bool(i % 2), args.n, i >= 2) for i in range(4)]
        for _ in range(args.n + 3):
            for mode in modes:
                next(mode, None)
            modes.append(modes.pop(0))
