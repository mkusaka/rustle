#!/usr/bin/env python3
"""Compare published Cargo tests on pinned nightly and the staged Ohm Rustle host.

Cold means a new empty Cargo target, warm means all Cargo artifacts are fresh.
Touched means Cargo rebuilt after only src/lib.rs changed its timestamp.
All three include test execution. Downloads, probes and touches are untimed.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import statistics
import subprocess
import tarfile
import tempfile
import time

TOOLS = Path(__file__).resolve().parent
BENCH = runpy.run_path(str(TOOLS / "bench-crate.py"))
TARGET = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()
invoke = BENCH["invoke"]
BENCH["PACKAGES"]["semver"] = (
    "1.0.27", "d767eb0aabc880b29956c35734170f26ed551a859dbd361d140cdbeca61ab1e2",
    [["test", "--test", "test_version_req"]])
NIGHTLY = b"8eb778d04094d3af4b26580cab327e0413eb1e02"
OHM = b"0b38077174b1df40ae83c6f02897361f5af1d321"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def host(root, plugin, work, tuned=None):
    cargo = root / "bin/cargo"
    rustc = root / "bin/rustc"
    lib = root / "lib/rustlib" / TARGET
    # Keep user Cargo config, wrappers, caches and instrumentation outside timed builds.
    env = dict(PATH=f"{root}/bin:/usr/bin:/bin", HOME=str(work),
               CARGO_HOME=str(work / ("ohm-home" if plugin else "nightly-home")), LC_ALL="C", RUSTC=str(rustc),
               LD_LIBRARY_PATH=f"{root}/lib:{lib}/lib")
    version = invoke(work, [rustc, "-vV"], env, "compiler probe")[0].stdout
    revision = OHM if plugin else NIGHTLY
    require(b"commit-hash: " + revision in version.splitlines() and
            b"host: " + TARGET.encode() in version.splitlines(), "unexpected host compiler")
    flags = ["-Clinker=gcc", *(["-Clinker-features=-lld"] if TARGET.startswith("x86_64-") else []), "-Clink-arg=-fuse-ld=bfd"]
    if plugin:
        clif, = (lib / "codegen-backends").glob("librustc_codegen_cranelift*.so")
        if tuned:
            require(tuned.name == "librustc_codegen_cranelift.so" and not tuned.samefile(clif)
                    and Path(str(tuned) + ".rustc-version").read_bytes() == version,
                    "expected distinct, version-matched tuned Cranelift")
            clif = tuned
        require(b"Cranelift version:" in version and b"LLVM version:" not in version and
                b"RUSTLE_RUSTC_V1\0" + version + b"\0" in plugin.read_bytes(),
                "expected matching Ohm and Rustle plugin")
        env.update(RUSTC_BOOTSTRAP="1", RUSTLE_ENGINE="cranelift", RUSTLE_HOSTED="1",
                   RUSTLE_CLIF_BACKEND=str(clif), RUSTLE_TRACE="1")
        flags.append(f"-Zcodegen-backend={plugin}")
    else:
        require(b"LLVM version:" in version, "expected stock nightly with LLVM")
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    invoke(work, [cargo, "--version"], env, "Cargo probe")
    return cargo, env


def fetch_env(env):
    # Allow ordinary registry proxies only while preparing the archive
    # and lockfile. Keep them out of every --frozen measurement.
    return dict(env, **{k: v for k, v in os.environ.items()
                        if k.lower() in ("https_proxy", "http_proxy", "no_proxy", "all_proxy")})


def archive(work, cargo, env, package):
    version = BENCH["PACKAGES"][package][0]
    # Reuse the existing checksum verifier. Populate the cache with the
    # pinned executable directly so a rustup proxy isn't required.
    cache = dict(os.environ)
    if cache.get("CARGO_HOME"):
        cache["CARGO_HOME"] = str(Path(cache["CARGO_HOME"]).absolute())
    lookup = BENCH["package"]
    try:
        return lookup(package, work, cache, False)
    except RuntimeError:
        fetch = dict(fetch_env(env), HOME=str(Path.home()),
                     CARGO_HOME=cache.get("CARGO_HOME", str(Path.home() / ".cargo")))
        invoke(work, [cargo, "info", f"{package}@{version}"], fetch, f"fetch {package}")
        return lookup(package, work, cache, False)


def touch(path):
    # Advance past the preceding build even on coarse filesystems. Never
    # postdate a source file, which could invalidate later warm measurements.
    before = path.read_bytes()
    threshold = max(path.stat().st_mtime_ns, time.time_ns())
    deadline = time.monotonic() + 3
    while True:
        os.utime(path)
        if path.stat().st_mtime_ns > threshold:
            break
        require(time.monotonic() < deadline, "crate source timestamp did not advance")
        time.sleep(0.01)
    require(path.read_bytes() == before, "crate source changed during touch")


# These are wall-time intervals. The driver and Rustle intervals overlap,
# so report each by name, never as a sum. Do not print user-controlled
# labels, source paths, compiler arguments or raw rustc diagnostics.
PASSES = {"total", "parse_crate", "expand_crate", "macro_expand_crate", "type_check_crate_bodies",
          "MIR_borrow_checking", "lint_checking", "ensuring_final_MIR_is_computable",
          "monomorphization_collector_root_collections", "monomorphization_collector_graph_walk",
          "partition_and_assert_distinct_symbols", "codegen_crate", "finish_ongoing_codegen",
          "incr_comp_persist_dep_graph", "incr_comp_persist_result_cache",
          "incr_comp_serialize_result_cache", "serialize_work_products", "run_linker"}
BACKEND = {"stock_partition", "backend_codegen", "backend_join", "backend_link"}


def intervals(stderr, rustle):
    times = {}
    for line in stderr.splitlines():
        if line.startswith(b'time: {"pass":'):
            record = json.loads(line[6:])
            key = record["pass"]
            if key in PASSES:
                times[key] = times.get(key, 0) + record["time"] * 1000
        elif line.startswith(b"rustle-timing: {"):
            record = json.loads(line.removeprefix(b"rustle-timing: "))
            key = record["phase"]
            if key in BACKEND:
                times[key] = times.get(key, 0) + record["elapsed_ns"] / 1e6
    expected = {"total", "codegen_crate", "run_linker"}
    if rustle:
        expected.update(["backend_codegen", "backend_join", "backend_link"])
    require(expected <= times.keys(), "incomplete compiler timings")
    return {key: round(value, 3) for key, value in times.items()}


def dynamic_pair(modes, hosts):
    for mode in list(modes):
        cargo, env = hosts[mode]
        flags = env["CARGO_ENCODED_RUSTFLAGS"] + "\x1f-Cprefer-dynamic"
        modes.append(mode + "-dynamic")
        hosts[modes[-1]] = cargo, dict(env, CARGO_ENCODED_RUSTFLAGS=flags)


def check_std(executable, env, dynamic):
    # Inspect after the timer stops. The driver's own shared std can live
    # in a separate directory, so match the target sysroot by SONAME.
    output = invoke(executable.parent, ["readelf", "-dW", executable], env, "ELF inspection")[0].stdout
    needed = re.findall(rb"\(NEEDED\)[^\n]*\[(libstd-[a-zA-Z0-9_]+\.so)\]", output)
    lib = Path(env["RUSTC"]).parent.parent / "lib/rustlib" / TARGET / "lib"
    require(len(needed) == int(dynamic) and all((lib / name.decode()).is_file() for name in needed),
            "unexpected crate target std linkage")


def sample(mode, tools, source, target, phase, profile=False, check_linkage=False, package="shlex"):
    cargo, env = tools
    label = f"{mode} {phase}"
    command_args, = BENCH["PACKAGES"][package][2]
    test_src = BENCH["source_path"](source, command_args)
    name = "test_version_req" if package == "semver" else package
    lib = source / "src/lib.rs"
    if phase == "touched":
        touch(lib)
    command = [cargo, *command_args, "--frozen", "--target", TARGET, "--message-format=json",
               "--", "--format=pretty", "--color=never"]
    if profile:
        # Keep profiling out of all timed runs, including the cold Cargo probes.
        flags = env["CARGO_ENCODED_RUSTFLAGS"] + "\x1f-Ztime-passes\x1f-Ztime-passes-format=json"
        env = dict(env, CARGO_ENCODED_RUSTFLAGS=flags, RUSTLE_TIMINGS="1")
    result, ms = invoke(source, command, dict(env, CARGO_TARGET_DIR=str(target),
                                            CARGO_BUILD_BUILD_DIR=str(target)), label)
    artifacts = []
    tests = []
    summaries = []
    for line in result.stdout.splitlines():
        if line.startswith(b'{"reason":'):
            event = json.loads(line)
            if event["reason"] == "compiler-artifact":
                artifacts.append(event)
        elif match := re.fullmatch(rb"test (.+) \.\.\. (ok|ignored.*)", line):
            tests.append(match.groups())
        elif match := re.match(rb"test result: ok\. (\d+) passed; 0 failed; (\d+) ignored;", line):
            summaries.append(tuple(map(int, match.groups())))
    require(artifacts and all(a["fresh"] == (phase == "warm") for a in artifacts) and
            any(a["target"]["name"] == name and a["profile"]["test"] and
                Path(a["target"]["src_path"]).resolve() == test_src and
                a["executable"] and Path(a["executable"]).is_relative_to(target)
                for a in artifacts), f"{label} unexpected Cargo artifacts or freshness")
    if package == "semver":
        require(len(artifacts) == 2 and any(
            a["target"]["name"] == package and a["target"]["kind"] == ["lib"]
            and Path(a["target"]["src_path"]).resolve() == lib for a in artifacts),
            "missing semver library or unexpected dependency compilation")
        require(len(tests) == 20 and all(outcome == b"ok" for _, outcome in tests),
                "incomplete version requirement suite")
    if check_linkage:
        executable, = [Path(a["executable"]) for a in artifacts if a["target"]["name"] == name
                       and a["profile"]["test"] and a["executable"]]
        check_std(executable, env, mode.endswith("-dynamic"))
    passed = sum(outcome == b"ok" for _, outcome in tests)
    require(passed and summaries == [(passed, len(tests) - passed)],
            f"{label} missing or inconsistent test results")
    # Cargo replays cached stderr on fresh runs. Only trust cold traces.
    if not mode.startswith("nightly-llvm") and phase == "cold":
        traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                  if line.startswith(b"rustle: {")]
        require(traces and all(t["hosted"] and t["backend"] == "cranelift" and
                               t["cranelift_items"] > 0 and t["llvm"] is False and
                               t["llvm_items"] == 0 and t["rattle_functions"] == 0 for t in traces),
                "missing Rustle Cranelift code generation")
    if profile:
        report = intervals(result.stderr, not mode.startswith("nightly-llvm"))
        print(json.dumps(dict(package=source.name, mode=mode, phase=phase, profile_ms=report)))
    return sorted(tests), ms


def measure(args, work):
    ohm = "ohm-rustle-driver" if args.optimized_driver else "ohm-rustle"
    if args.all_driver:
        ohm = "ohm-rustle-driver-all"
    modes = ["nightly-llvm", ohm]
    hosts = {modes[0]: host(args.nightly.resolve(strict=True), None, work),
             modes[1]: host(args.driver.resolve(strict=True), args.plugin.resolve(strict=True), work)}
    if args.tuned:
        modes.append(ohm + "-tuned")
        hosts[modes[-1]] = host(args.driver.resolve(strict=True), args.plugin.resolve(strict=True),
                                work, args.tuned.resolve(strict=True))
    if args.prefer_dynamic:
        dynamic_pair(modes, hosts)
    package = args.package
    _, checksum, (command_args,) = BENCH["PACKAGES"][package]
    crate = archive(work, *hosts[modes[0]], package)
    # Both copies must come from the same verified bytes even if another
    # process modifies or evicts Cargo's shared cache during the benchmark.
    snapshot = crate.read_bytes()
    require(hashlib.sha256(snapshot).hexdigest() == checksum, "crate cache changed during lookup")
    phases = ("cold", "warm", "touched")
    times = {mode: {phase: [] for phase in phases} for mode in modes}
    reference = None
    for mode in modes:
        with tarfile.open(fileobj=io.BytesIO(snapshot)) as data:
            data.extractall(work / mode, filter="data")
        if package == "semver":
            # Even disabled optional dependencies need a registry index
            # entry for --frozen. Keep this fetch outside timed builds.
            cargo, env = hosts[mode]
            invoke(work / mode / crate.stem, [cargo, "fetch", "--locked", "--target", TARGET],
                   fetch_env(env), "fetch semver lockfile dependencies")
    # Reuse each target for exactly one warm run and one touched rebuild.
    # Rotate the starting host across rounds to limit order bias.
    for _ in range(args.samples):
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            for phase in phases:
                for mode in modes:
                    source = work / mode / crate.stem
                    tests, ms = sample(mode, hosts[mode], source, Path(tmp) / mode, phase,
                                       check_linkage=args.prefer_dynamic, package=package)
                    if reference is None:
                        reference = tests
                    require(tests == reference, "crate test names or outcomes differ")
                    times[mode][phase].append(ms)
        modes.append(modes.pop(0))
    passed = sum(outcome == b"ok" for _, outcome in reference)
    for mode, runs in times.items():
        print(json.dumps(dict(package=crate.stem, mode=mode, command=" ".join(command_args),
                              mir_adapter=False, rattle_functions=0,
                              samples=args.samples, passed=passed, failed=0, ignored=len(reference) - passed,
                              cold_median_ms=round(statistics.median(runs["cold"]), 2),
                              warm_median_ms=round(statistics.median(runs["warm"]), 2),
                              touched_median_ms=round(statistics.median(runs["touched"]), 2))))

    if args.profile:
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            for mode in modes:
                for phase in ("cold", "touched"):
                    tests, _ = sample(mode, hosts[mode], work / mode / crate.stem,
                                      Path(tmp) / mode, phase, profile=True,
                                      check_linkage=args.prefer_dynamic, package=package)
                    require(tests == reference, "profiled crate tests differ")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path, metavar="DRIVER")
    parser.add_argument("plugin", type=Path, metavar="PLUGIN")
    parser.add_argument("nightly", type=Path, metavar="NIGHTLY_SEED")
    parser.add_argument("--package", choices=("shlex", "semver"), default="shlex")
    parser.add_argument("-n", "--samples", type=int, default=6, help="cold, warm and touched runs per host")
    parser.add_argument("--tuned", type=Path, help="second version-stamped Cranelift plugin for paired runs")
    labels = parser.add_mutually_exclusive_group()
    labels.add_argument("--optimized-driver", action="store_true", help="label the validated optimized driver")
    labels.add_argument("--all-driver", action="store_true", help="label the optimized driver and dependencies")
    parser.add_argument("--prefer-dynamic", action="store_true",
                        help="also benchmark -Cprefer-dynamic variants and check ELF std dependencies")
    parser.add_argument("--profile", action="store_true", help="profile additional, separately compiled samples")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("expected a positive sample count")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            measure(args, Path(tmp).resolve())
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError):
        raise SystemExit("Could not complete the isolated Ohm benchmark") from None
