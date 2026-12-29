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
        result.update(hit=event["hit"], changed=event.get("changed", 0),
                      sent=sum(e["sent"] for e in leaves), reused=sum(e["reused"] for e in leaves))
    return result


def compare_host_opt(root, archive, options):
    """Compare portable backend and CLI builds without changing shlex or its std."""
    host = options.host.resolve(strict=True)
    shared = (options.portable / "sysroot").resolve(strict=True)
    environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]
    case = fixture(root / "paired", archive, options.n + 1)
    runners = {}
    build = {k: v for k, v in os.environ.items()
             if not k.startswith(("CARGO_PROFILE_", "RUSTLE_BOOTSTRAP_"))}
    for level in (0, 1):
        product = root / f"product-{level}"
        subprocess.run([ROOT / "tools/build-portable.sh", host, product,
                        "--benchmark-sysroot", shared], check=True, cwd=ROOT,
                       env=dict(build, CARGO_PROFILE_DEV_OPT_LEVEL=str(level)))
        env = environment(host, product, False)
        env.update(CARGO_TARGET_DIR=str(root / f"target-{level}"), RUSTLE_SYSROOT=str(shared))
        if {k: v for k, v in env.items() if k.startswith("CARGO_PROFILE_")} != {
                "CARGO_PROFILE_DEV_DEBUG": "0"}:
            raise RuntimeError("unexpected shlex profile override")
        runners[level] = env

    samples = {0: [], 1: []}
    counts = set()
    for step in range(options.n + 1):
        # Discard the cold pair. Use an ABBA schedule so both
        # directions of the alternating source change see both orders.
        for level in ((0, 1) if step % 4 in (1, 0) else (1, 0)):
            row = run(case, "hosted", runners[level], step, None)
            if step:
                counts.add(row["quick"])
                samples[level].append(row["ms"])
    if len(counts) != 1:
        raise RuntimeError("Quick function count changed across host builds or edits")
    deltas = [b - a for a, b in zip(samples[0], samples[1], strict=True)]
    print(json.dumps(dict(package=archive.stem, mode="cranelift-host-opt", pairs=options.n,
                          quick_per_edit=counts.pop(),
                          median_ms={f"opt_{k}": round(statistics.median(v), 2)
                                     for k, v in samples.items()},
                          paired_median_ms_opt_1_minus_0=round(statistics.median(deltas), 2))),
          flush=True)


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
                  RUSTLE_LINK_TRACE=str(link))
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
            result.update({k: sum(r[k] for r in rows) for k in ("hit", "changed", "sent", "reused")})
        if options.portable and mode != "llvm":
            result["mode"] = "cranelift" if mode == "hosted" else "cranelift-daemon"
        print(json.dumps(result), flush=True)
    if archive and options.portable and options.compare_host_opt:
        compare_host_opt(root, archive, options)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=30)
    parser.add_argument("--package", choices=("std", "shlex"), action="append")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--portable", type=Path, help="compare a staged Rustle product to stock Cargo")
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--compare-host-opt", action="store_true",
                        help="also compare host product opt-levels 0 and 1 on portable shlex edits")
    options = parser.parse_args()
    if options.compare_host_opt and (not options.portable or (options.package and "shlex" not in options.package)):
        parser.error("--compare-host-opt requires --portable and the shlex workload")
    if os.environ.get("GITHUB_REF", "").startswith("refs/heads/ci/perf-"):
        options.compare_host_opt = True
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
