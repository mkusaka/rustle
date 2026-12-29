#!/usr/bin/env python3
"""Measure source write through Cargo and process exit. Validate each result after timing.

The std binary changes one mask among 32 calls. A temporary copy of shlex has
one fixed libtest probe for its public quoting API. Each edit changes one byte
in its existing single_quoted_ok predicate. The stock and Rustle runs use the
same dev profile (incremental, no debug info) and separate Cargo targets.
"""
import argparse
import json
import math
import os
from pathlib import Path
import runpy
import statistics
import subprocess
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
CRATES = runpy.run_path(str(ROOT / "tools/bench-crate.py"))
MODES = ("llvm", "hosted", "daemon")


def fixture(root, archive, count):
    if archive:
        with tarfile.open(archive) as data:
            data.extractall(root, filter="data")
        root /= archive.stem
        with (root / "src/lib.rs").open("a") as lib:
            lib.write("""
#[test]
fn edit_probe() {
    println!("result={}", try_quote("x ^").unwrap());
}
""")
        path = root / "src/bytes.rs"
        text = path.read_text()
        anchor = "b'^' => false,"
        if text.count(anchor) != 2:
            raise RuntimeError("unexpected shlex source")
        changed = text.replace(anchor, "b'_' => false,", 1)
        variants = [(text, "'x ''^'"), (changed, "'x ^'")]
        edits = [variants[i % 2] for i in range(count)]
        args = ["test", "--locked", "--lib", "--", "--exact", "edit_probe", "--nocapture"]
    else:
        (root / "src").mkdir(parents=True)
        (root / "Cargo.toml").write_text(
            '[package]\nname="hosted_edits"\nversion="0.0.0"\nedition="2021"\n')
        path = root / "src/main.rs"
        leaves = "".join(f"#[inline(never)] fn f{i}(x:u32)->u32 {{ x ^ {i} }}\n" for i in range(31))
        calls = "".join(f"let x = f{i}(x);\n" for i in range(31))
        prefix = leaves + "#[inline(never)] fn change(x:u32)->u32 { x ^ "
        suffix = "}\nfn main() { let x = change(std::hint::black_box(42));\n" + calls
        suffix += 'println!("result={x}"); }\n'
        # XOR of the 31 fixed masks (0 through 30) is 31.
        edits = [(prefix + str(i) + suffix, str(42 ^ i ^ 31)) for i in range(200, 200 + count)]
        args = ["run"]
    return root, path, edits, args


def link_bytes(event):
    # Preparation is attributed to the hit consuming the image. It is not
    # a foreground copy, and old daemons never prepared a background image.
    values = {name: event[name] for name in ("patch_bytes", "copied_bytes", "cloned_bytes")}
    values["prepared_bytes"] = event.get("prepared_bytes", 0)
    if any(type(n) is not int or n < 0 for n in values.values()):
        raise RuntimeError("invalid link byte count")
    return values


def link_summary(hits):
    sizes = [link_bytes(event) for event in hits]
    result = dict(prepared_hits=sum(row["prepared_bytes"] > 0 for row in sizes))
    if sizes:
        result["median_bytes_per_hit"] = {
            field: statistics.median(row[field] for row in sizes) for field in sizes[0]
        }
        result["total_bytes_on_hits"] = {
            field: sum(row[field] for row in sizes) for field in sizes[0]
        }
    return result


def run(case, mode, env, step, link):
    root, source, edits, args = case
    text, expected = edits[step]
    portable = env.get("RUSTLE_ENGINE") == "cranelift"
    command = ["cargo"] if portable else ["cargo", CRATES["TOOLCHAIN"]]
    if mode != "llvm":
        command.append("rustle")
    command.extend([args[0], "--offline", "--quiet", "--target", CRATES["TARGET"], *args[1:]])
    if mode == "daemon":
        link.write_bytes(b"")
    start = time.monotonic_ns()
    source.write_text(text)
    proc = subprocess.run(command, cwd=root, env=env, text=True, capture_output=True, timeout=120)
    elapsed = (time.monotonic_ns() - start) / 1e6
    label = f"{root.name} {mode} step {step}"
    if proc.returncode:
        raise RuntimeError(f"{label} failed with status {proc.returncode}")
    markers = [s for s in proc.stdout.splitlines() if s.startswith("result=")]
    if markers != ["result=" + expected]:
        raise RuntimeError(f"{label} did not produce the expected output")
    if args[0] == "test" and "test result: ok. 1 passed; 0 failed;" not in proc.stdout:
        raise RuntimeError(f"{label} did not pass the test")

    def traces(prefix):
        return [json.loads(s[len(prefix):]) for s in proc.stderr.splitlines()
                if s.startswith(prefix + "{")]

    units = traces("rustle: ")
    quick = sum(u["rattle_functions"] for u in units)
    if mode != "llvm" and (not quick or not all(u["hosted"] for u in units)):
        raise RuntimeError(f"{label} missing Quick compilation")
    if portable and any(u["backend"] != "cranelift" or u["llvm"] or u["llvm_items"] for u in units):
        raise RuntimeError(f"{label} unexpected code generator")
    result = dict(ms=elapsed, quick=quick)
    if mode == "daemon":
        leaves = traces("rustle-leaves: ")
        events = [json.loads(s) for s in link.read_text().splitlines()]
        if not leaves or len(events) != 1:
            raise RuntimeError(f"{label} expected resident Quick and one linker result")
        event, = events
        if event["hit"] and event["changed"] != 1:
            raise RuntimeError(f"{label} expected exactly one changed function")
        if event["hit"]:
            result.update(link_bytes(event))
        result.update(hit=event["hit"], changed=event.get("changed", 0),
                      sent=sum(e["sent"] for e in leaves), reused=sum(e["reused"] for e in leaves))
    return result


def measure(root, name, options, env):
    archive = CRATES["package"](name, root, env, options.fetch) if name == "shlex" else None
    n = options.n
    cases = {m: fixture(root / m, archive, n + 1) for m in MODES}
    samples = {m: [] for m in MODES}
    link = root / "links"
    compiler = dict(env, RUSTLE_ENGINE="hosted")
    if options.portable:
        environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]
        compiler = environment(options.host.resolve(strict=True), options.portable.resolve(strict=True), False)
    daemon = dict(compiler, RUSTLE_MODE="daemon", RUSTLE_SOCKET=str(root / "ipc" / "d"),
                  RUSTLE_LINK_TRACE=str(link), RUSTLE_PREWRITE=os.getenv("RUSTLE_PREWRITE", "0"))
    runners = {"llvm": env, "hosted": compiler, "daemon": daemon}
    try:
        for step in range(n + 1):
            # Rotate the first mode each round, including a discarded cold build.
            shift = step % len(MODES)
            for m in MODES[shift:] + MODES[:shift]:
                row = run(cases[m], m, runners[m], step, link)
                if step:
                    samples[m].append(row)
    finally:
        if Path(daemon["RUSTLE_SOCKET"]).exists():
            subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"],
                           env=dict(daemon, RUSTLE_ENGINE="direct"), check=True,
                           capture_output=True, timeout=10)
    for mode, rows in samples.items():
        times = sorted(row["ms"] for row in rows)
        counts = {row["quick"] for row in rows}
        if len(counts) != 1:
            raise RuntimeError(f"{name} {mode}: Quick function count changed between edits")
        result = dict(package=archive.stem if archive else "std-32", mode=mode, samples=n,
                      median_ms=round(statistics.median(times), 2),
                      p95_ms=round(times[math.ceil(n * .95) - 1], 2),
                      quick_per_edit=counts.pop())
        if mode == "daemon":
            result["prewrite"] = daemon["RUSTLE_PREWRITE"] == "1"
            result.update(link_summary([row for row in rows if row["hit"]]))
            result.update({k: sum(r[k] for r in rows) for k in ("hit", "changed", "sent", "reused")})
        if options.portable and mode != "llvm":
            result["mode"] = "cranelift" if mode == "hosted" else "cranelift-daemon"
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=30)
    parser.add_argument("--package", choices=("std", "shlex"), action="append")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--portable", type=Path, help="compare a staged Rustle product to stock Cargo")
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    options = parser.parse_args()
    if not 1 <= options.n <= 799:
        parser.error("use 1..799 edits so each synthetic mask has three digits")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_", "CARGO_PROFILE_"))
           and k not in ("CARGO_TARGET_DIR", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS")}
    for key in ("RUSTLE_BACKEND", "RUSTLE_MIR_ADAPTER"):
        if os.getenv(key):
            env[key] = str(Path(os.environ[key]).resolve())
    env.update(PATH=str(ROOT / "bin") + os.pathsep + str(ROOT / "target/tools") + os.pathsep + env["PATH"],
               CARGO_INCREMENTAL="1", CARGO_PROFILE_DEV_DEBUG="0", RUSTLE_TRACE="1")
    for name in options.package or ("std", "shlex"):
        with tempfile.TemporaryDirectory() as folder:
            measure(Path(folder), name, options, env)
