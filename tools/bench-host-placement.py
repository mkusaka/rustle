#!/usr/bin/env python3
"""Compare cold rustc CGU placement on many roots sharing an inline call chain."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile

TRIPLE = "x86_64-unknown-linux-gnu"


def fixture():
    lines = ["#[inline] pub fn h0(x:u32) -> u32 { x }"]
    for i in range(1, 40):
        lines.append(f"#[inline] pub fn h{i}(x:u32) -> u32 {{ h{i-1}(x).wrapping_add(1) }}")
    for i in range(128):
        lines.append(f"#[inline(never)] pub fn f{i}(x:u32) -> u32 {{ h39(x) ^ {i} }}")
    calls = ", ".join(f"f{i}(x)" for i in range(128))
    lines.append("fn main() { let x = std::hint::black_box(1);")
    lines.append(f"for (i, result) in [{calls}].into_iter().enumerate() {{")
    lines.append("assert_eq!(result, 40 ^ i as u32); } }")
    return "\n".join(lines)


def compile_once(root, host):
    lib = host / "lib"
    env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join(
        map(str, [lib, lib / "rustlib" / TRIPLE / "lib"])))
    command = [host / "bin/rustc", "--edition=2024", "-Copt-level=2", "-Zinline-mir=no",
               "-Ccodegen-units=2", "-Clinker=gcc", "-Clinker-features=-lld",
               "-Clink-arg=-fuse-ld=bfd", "-Ztime-passes", "-Zprint-mono-items=yes",
               "graph.rs", "-o", "graph"]
    proc = subprocess.run(command, env=env, cwd=root, text=True, capture_output=True, timeout=180)
    if proc.returncode:
        raise RuntimeError("placement fixture compilation failed")
    subprocess.run(["./graph"], env=env, cwd=root, check=True, capture_output=True, timeout=10)
    items = sorted(line for line in proc.stdout.splitlines() if line.startswith("MONO_ITEM "))
    if any(not any(line.startswith(f"MONO_ITEM fn h{i} ") for line in items) for i in range(40)):
        raise RuntimeError("missing inline chain")
    elapsed, = [float(line.split()[1].rstrip(";")) for line in proc.stderr.splitlines()
                if line.startswith("time:") and line.endswith("partition_and_assert_distinct_symbols")]
    return items, elapsed * 1000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("-n", type=int, default=10)
    opts = parser.parse_args()
    if opts.n < 1:
        parser.error("positive sample count required")
    hosts = dict(baseline=opts.baseline.resolve(), candidate=opts.candidate.resolve())
    samples = {key: [] for key in hosts}
    expected = None
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "graph.rs").write_text(fixture())
        for step in range(opts.n):
            for key in (reversed(hosts) if step % 2 else hosts):
                items, ms = compile_once(root, hosts[key])
                if expected is not None and items != expected:
                    raise RuntimeError("CGU placement changed")
                expected = items
                samples[key].append(ms)
    for key, times in samples.items():
        print(json.dumps(dict(mode=key, samples=len(times), mono_items=len(expected),
                              median_partition_and_symbols_ms=statistics.median(times))))


if __name__ == "__main__":
    main()
