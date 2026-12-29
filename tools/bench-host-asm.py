#!/usr/bin/env python3
"""A/B benchmark for two Cranelift hosts, before and after MIR assembly caching."""
import argparse
import json
import os
from pathlib import Path
import resource
import runpy
import statistics
import subprocess
import tempfile
import time

BENCH = runpy.run_path(str(Path(__file__).with_name("bench-hosted-edits.py")))
TRIPLE = BENCH["CRATES"]["TARGET"]
ASM_QUERY = "rustle_asm_symbols"
PARTITION = "partition_and_assert_distinct_symbols"


def run(cmd, cwd, env):
    proc = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=180)
    if proc.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} failed (status {proc.returncode})")
    return proc


def validate(host, folder, candidate):
    lib = host / "lib"
    env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join(
        map(str, (lib, lib / "rustlib" / TRIPLE / "lib"))))
    rustc = host / "bin/rustc"
    version = run([rustc, "-vV"], folder, env).stdout
    if "Cranelift version:" not in version or "LLVM version:" in version:
        raise RuntimeError("expected a staged Cranelift compiler")
    # Assert an actual disk load on a second rustc invocation. These queries
    # have opaque keys, so rustc_clean checks the dep kind across all items.
    # Keep the debug graph and its extra work outside the timed crate.
    query = ASM_QUERY if candidate else "size_estimate"
    for revision in range(2):
        (folder / "check.rs").write_text(f"""
#![feature(rustc_attrs)]
#![allow(internal_features)]
#[rustc_clean(cfg="warm", loaded_from_disk="{query}")]
#[inline(never)] pub fn fixed() -> usize {{ 42 }}
pub fn changed() -> usize {{ fixed() + {revision} }}
""")
        result = run([rustc, "--crate-type=lib", "--edition=2024", "-Cincremental=check-cache",
                      "-Zquery-dep-graph", "-Zincremental-info", "-Zincremental-verify-ich=yes",
                      "--cfg", "warm" if revision else "cold", "check.rs"], folder, env)
        if (ASM_QUERY in result.stderr) != candidate:
            raise RuntimeError("expected the assembly query on the candidate only")
    return rustc, env


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def compile_edit(compiler, fixture, step):
    rustc, env = compiler
    root, source, edits, args = fixture
    text, expected = edits[step]
    source.write_text(text)
    cmd = [rustc, "--test", "--edition=2018", "--crate-name=shlex", '--cfg=feature="std"',
           "-Cincremental=cache", "-Cdebuginfo=0", "-Copt-level=0", "-Clinker=gcc",
           "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Ztime-passes",
           "-Ztime-passes-format=json", "src/lib.rs", "-o", "probe"]
    start_cpu = cpu()
    start = time.monotonic_ns()
    result = run(cmd, root, env)
    elapsed = (time.monotonic_ns() - start) / 1e6
    cpu_ms = (cpu() - start_cpu) * 1000
    timings = [json.loads(line.removeprefix("time: ")) for line in result.stderr.splitlines()
               if line.startswith("time: {")]
    partition, = [record["time"] * 1000 for record in timings if record["pass"] == PARTITION]
    output = run(["./probe", *args[args.index("--") + 1:]], root, env).stdout
    if "1 passed; 0 failed;" not in output or "result=" + expected not in output.splitlines():
        raise RuntimeError("unexpected shlex edit result")
    return dict(wall_ms=elapsed, cpu_ms=cpu_ms, partition_ms=partition)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("-n", type=int, default=10)
    parser.add_argument("--fetch", action="store_true")
    opts = parser.parse_args()
    if opts.n < 1:
        parser.error("positive sample count required")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        archive = BENCH["CRATES"]["package"]("shlex", root, os.environ, opts.fetch)
        cases = {}
        for name in ("baseline", "candidate"):
            folder = root / name
            folder.mkdir()
            compiler = validate(getattr(opts, name).resolve(), folder, name == "candidate")
            fixture = BENCH["fixture"](folder / "src", archive, opts.n + 1)
            cases[name] = compiler, fixture
            compile_edit(*cases[name], 0)  # Exclude the cold compile.
        samples = {name: [] for name in cases}
        for step in range(1, opts.n + 1):
            for name in (cases if step % 2 else reversed(cases)):
                samples[name].append(compile_edit(*cases[name], step))
    for name, rows in samples.items():
        medians = {metric: round(statistics.median(row[metric] for row in rows), 3)
                   for metric in rows[0]}
        print(json.dumps(dict(package=archive.stem, host=name, samples=len(rows),
                              loaded_from_disk=ASM_QUERY if name == "candidate" else "size_estimate",
                              medians=medians)))


if __name__ == "__main__":
    main()
