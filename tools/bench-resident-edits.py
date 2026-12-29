"""Compare single-shot Cargo to a running Rustle watcher, from edit to outcome."""
import argparse
import json
import math
import os
from pathlib import Path
import runpy
import select
import signal
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
bench = runpy.run_path(str(ROOT / "tools/bench-hosted-edits.py"))
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]


def outcome(proc, action, expected, phases=None):
    # A marker is emitted after Cargo exits. Require new rustc work, not
    # simply a successful no-op caused by an unrelated filesystem event.
    deadline = time.monotonic() + 180
    marker = f"rustle: cargo {action} exit status: 0, waiting for edits\n".encode()
    data = bytearray()
    while not data.endswith(marker):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
            raise RuntimeError("watch timeout")
        block = os.read(proc.stdout.fileno(), 65536)
        if not block or b", waiting for edits\n" in data + block and not (data + block).endswith(marker):
            raise RuntimeError("watch or Cargo failed")
        data.extend(block)
    end = time.monotonic_ns()
    lines = data.decode().splitlines()
    if [s for s in lines if s.startswith("result=")] != ["result=" + expected]:
        raise RuntimeError("incorrect output after edit")
    if action == "test" and "test result: ok. 1 passed; 0 failed;" not in data.decode():
        raise RuntimeError("missing successful test")
    if not any(s.startswith("rustle-leaves: {") for s in lines):
        raise RuntimeError("resident Quick transport fell back to one-shot compilation")
    units = [json.loads(s[8:]) for s in lines if s.startswith("rustle: {")]
    if ("rustle: resident compiler status 0" not in lines or not units
            or not any(u["rattle_functions"] for u in units)
            or any(u["backend"] != "cranelift" or u["llvm"] or u["llvm_items"] for u in units)):
        raise RuntimeError("expected fresh resident Quick and Cranelift codegen")
    if phases is not None:
        phases.append([line.removeprefix("rustle-timing: ") for line in lines
                       if line.startswith("rustle-timing: ")])
    return end


# Only emit phase labels from the compiler and linker protocols. In
# particular, never copy arbitrary event fields or child output to CI.
BACKEND_PHASES = frozenset((
    "backend_codegen", "backend_join", "backend_link", "leaf_scan",
    "quick_assemble", "quick_compile", "quick_format", "repartition", "stock_partition",
))


def phase_times(lines, event):
    # Intervals may nest. Sum only repeated occurrences of the same
    # phase within this edit, and leave absent phases unsampled.
    totals = {}
    for line in lines:
        record = json.loads(line)
        name = record["phase"]
        ns = record["elapsed_ns"]
        if name not in BACKEND_PHASES or type(ns) is not int or ns < 0:
            raise RuntimeError("invalid resident timing record")
        totals[name] = totals.get(name, 0) + ns
    if not totals:
        raise RuntimeError("missing resident backend timings")
    if event["hit"]:
        for name in ("link_setup", "link_exchange"):
            ns = event[name + "_ns"]
            if type(ns) is not int or ns < 0:
                raise RuntimeError("invalid link timing record")
            totals[name] = ns
    return {name: value / 1e6 for name, value in totals.items()}


def distribution(values):
    if not values:
        return dict(samples=0)
    return dict(samples=len(values), median_ms=round(statistics.median(values), 3),
                p95_ms=round(sorted(values)[math.ceil(.95 * len(values)) - 1], 3))


def phase_summary(edits):
    groups = {}
    for _, _, _, phases in edits:
        for name, value in phases.items():
            groups.setdefault(name, []).append(value)
    return {name: distribution(values) for name, values in sorted(groups.items())}


def timing_summary(times, records, events, prewrite):
    # The watcher processes one edit at a time. Pair all three streams
    # before filtering hits, so a relink cannot shift the next sample.
    if not times or len(times) != len(records) or len(times) != len(events):
        raise RuntimeError("unmatched resident edits and link events")
    edits = []
    for index, (ms, lines, event) in enumerate(zip(times, records, events, strict=True), 1):
        if type(event.get("hit")) is not bool:
            raise RuntimeError("invalid link event")
        if not event["hit"]:
            kind = "delta_miss"
        elif not prewrite:
            kind = "baseline"
        elif event.get("prepared_bytes", 0):
            kind = "prepared_hit"
        else:
            kind = "prepared_miss"
        edits.append((index, ms, kind, phase_times(lines, event)))

    # Report the actual end-to-end p95 edit alongside independent phase
    # quantiles. The slowest link need not occur on the slowest edit.
    rank = math.ceil(.95 * len(edits)) - 1
    index, ms, kind, phases = sorted(edits, key=lambda edit: edit[1])[rank]
    result = dict(phases=phase_summary(edits), p95_edit=dict(
        edit=index, elapsed_ms=round(ms, 3), publication=kind,
        phases_ms={name: round(value, 3) for name, value in sorted(phases.items())}))
    if prewrite:
        groups = {}
        for kind in ("prepared_hit", "prepared_miss", "delta_miss"):
            selected = [edit for edit in edits if edit[2] == kind]
            groups[kind] = distribution([edit[1] for edit in selected])
            if selected:
                groups[kind]["phases"] = phase_summary(selected)
        result["by_publication"] = groups
    return result


def daemon_status(env):
    reply = subprocess.run([ROOT / "bin/rustle-driver", "daemon", "status"],
                           env=dict(env, RUSTLE_ENGINE="direct"), check=True,
                           capture_output=True, timeout=10)
    return json.loads(reply.stdout)


def prewrite_lifetime(env, pid):
    # This socket belongs to just one fixture. Count the complete lifetime,
    # including cold-start preparation and the unused image after the last edit.
    deadline = time.monotonic() + 10
    while True:
        status = daemon_status(env)
        if status["pid"] != pid:
            raise RuntimeError("resident daemon restarted during benchmark")
        stats = status.get("prewrite")
        enabled = env["RUSTLE_PREWRITE"] == "1"
        if stats is None and not enabled:
            return None  # Older daemons have no counters.
        if (not isinstance(stats, dict) or stats.get("enabled") is not enabled
                or type(stats.get("busy")) is not bool):
            raise RuntimeError("missing or mismatched prewrite status")
        if not stats["busy"]:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("prewrite did not finish after the last edit")
        time.sleep(0.025)
    fields = ("completed_images", "completed_bytes", "published_images", "published_bytes",
              "failed_attempts")
    if any(type(stats.get(k)) is not int or stats[k] < 0 for k in fields):
        raise RuntimeError("invalid prewrite counters")
    result = {k: stats[k] for k in fields}
    for unit in ("images", "bytes"):
        unused = stats["completed_" + unit] - stats["published_" + unit]
        if unused < 0:
            raise RuntimeError("prewrite publications exceeded completions")
        result["unused_completed_" + unit] = unused
    return result


def paired_runs(value):
    count = int(value)
    if count < 2 or count % 2:
        raise argparse.ArgumentTypeError("--paired-runs requires an even count of at least two")
    return count


def edit_order(step, repetition):
    # Step zero is the untimed cold build. Reverse every source position
    # across consecutive runs, including the two alternating shlex variants.
    if (step + repetition) % 2:
        return "llvm", "resident-watch"
    return "resident-watch", "llvm"


def paired_summary(runs):
    """Positive deltas mean the resident watcher took longer than stock Cargo."""
    by_first = {"llvm": [], "resident-watch": []}
    medians = []
    for repetition, samples in enumerate(runs):
        deltas = []
        for step, (llvm, resident) in enumerate(
                zip(samples["llvm"], samples["resident-watch"], strict=True), 1):
            delta = resident - llvm
            by_first[edit_order(step, repetition)[0]].append(delta)
            deltas.append(delta)
        medians.append(statistics.median(deltas))
    return dict(paired_runs=len(runs),
                resident_minus_llvm=distribution(by_first["llvm"] + by_first["resident-watch"]),
                delta_by_first_mode={mode: distribution(values) for mode, values in by_first.items()},
                run_median_delta_ms=[round(value, 3) for value in medians],
                run_median_delta_stdev_ms=round(statistics.stdev(medians), 3))


def compare(folder, opts, name, repetition=0):
    stock = {k: v for k, v in os.environ.items()
             if not k.startswith(("RUSTLE_", "RUSTC", "RUSTDOC", "CARGO_BUILD_", "CARGO_PROFILE_"))
             and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
    stock.update(CARGO_INCREMENTAL="1", CARGO_PROFILE_DEV_DEBUG="0")
    crates = bench["CRATES"]
    archive = crates["package"](name, folder, stock, opts.fetch) if name == "shlex" else None
    control = bench["fixture"](folder / "llvm", archive, opts.n + 1)
    root, source, edits, args = bench["fixture"](folder / "watch", archive, opts.n + 1)
    source.write_text(edits[0][0])
    if not archive:
        subprocess.run(["cargo", crates["TOOLCHAIN"], "generate-lockfile", "--offline"],
                       cwd=root, env=stock, check=True, capture_output=True)
    trace = folder / "links"
    env = environment(opts.host.resolve(strict=True), opts.portable.resolve(strict=True), False)
    env.update(RUSTLE_RESIDENT="1", RUSTLE_MODE="daemon", RUSTLE_SOCKET=str(folder / "ipc/d"),
               RUSTLE_LINK_TRACE=str(trace), RUSTLE_PREWRITE="1" if opts.prewrite else "0",
               RUSTLE_SYNC="0" if opts.no_sync else "1")
    command = ["cargo", "rustle", "watch", "--run-tests" if archive else "--run",
               "--offline", "--quiet", "--target", crates["TARGET"], *args[1:]]
    phases = [] if opts.timings else None
    if opts.timings:
        env["RUSTLE_TIMINGS"] = "1"
    samples = {"llvm": [], "resident-watch": []}
    if edit_order(0, repetition)[0] == "llvm":
        bench["run"](control, "llvm", stock, 0, trace)
    proc = subprocess.Popen(command, env=env, cwd=root, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        outcome(proc, args[0], edits[0][1])
        pid = daemon_status(env)["pid"]
        if edit_order(0, repetition)[0] != "llvm":
            bench["run"](control, "llvm", stock, 0, trace)
        for step, (text, expected) in enumerate(edits[1:], 1):
            for mode in edit_order(step, repetition):
                if mode == "llvm":
                    ms = bench["run"](control, mode, stock, step, trace)["ms"]
                else:
                    start = time.monotonic_ns()
                    source.write_text(text)
                    ms = (outcome(proc, args[0], expected, phases) - start) / 1e6
                samples[mode].append(ms)
        # No status polling or waiting for the worker inside a timed sample.
        lifetime = prewrite_lifetime(env, pid)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)
        if Path(env["RUSTLE_SOCKET"]).exists():
            subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"],
                           env=dict(env, RUSTLE_ENGINE="direct"), check=True,
                           capture_output=True, timeout=10)
    events = [json.loads(s) for s in trace.read_text().splitlines()]
    if len(events) != opts.n + 1:
        raise RuntimeError("unexpected link count")
    hits = [event for event in events[1:] if event["hit"]]
    if any(event["changed"] != 1 for event in hits):
        raise RuntimeError("expected exactly one changed function per delta link")
    publication = bench["link_summary"](hits)
    if lifetime is not None:
        published = sum(event.get("prepared_bytes", 0) for event in hits)
        if (lifetime["published_bytes"] != published
                or lifetime["published_images"] != publication["prepared_hits"]):
            raise RuntimeError("daemon and link trace disagree on prewritten publications")
        publication["prewrite_lifetime"] = lifetime
    if phases is not None:
        publication.update(timing_summary(samples["resident-watch"], phases, events[1:], opts.prewrite))
    package = archive.stem if archive else "std-32"
    for mode, times in samples.items():
        row = dict(package=package, mode=mode, samples=len(times),
                   median_ms=round(statistics.median(times), 2),
                   p95_ms=round(sorted(times)[math.ceil(.95 * len(times)) - 1], 2))
        if opts.paired_runs > 1:
            row.update(paired_run=repetition + 1, first_edit_mode=edit_order(1, repetition)[0],
                       prewrite=opts.prewrite, sync=not opts.no_sync)
        if mode != "llvm":
            row["sync"] = not opts.no_sync
            row["prewrite"] = opts.prewrite
            row.update(publication)
            row["delta_links"] = len(hits)
        print(json.dumps(row), flush=True)
    return package, samples


def measure(opts, name):
    runs = []
    for repetition in range(opts.paired_runs):
        with tempfile.TemporaryDirectory() as tmp:
            package, samples = compare(Path(tmp), opts, name, repetition)
        runs.append(samples)
    if opts.paired_runs > 1:
        row = dict(package=package, mode="paired", sync=not opts.no_sync,
                   prewrite=opts.prewrite, **paired_summary(runs))
        print(json.dumps(row), flush=True)


def comparisons(opts, ref):
    # Only the synchronized timing pass gets a second, otherwise identical
    # sample set. Each run uses a new daemon, socket, target and cold build.
    runs = [opts]
    if (opts.timings and not opts.no_sync and not opts.prewrite
            and ref.startswith("refs/heads/ci/perf-")):
        runs.append(argparse.Namespace(**{**vars(opts), "prewrite": True}))
    return runs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=30)
    parser.add_argument("--paired-runs", type=paired_runs, default=1, metavar="N",
                        help="repeat with fresh builds and reverse compiler order on alternate runs "
                             "(even N >= 2). Positive deltas mean the watcher took longer.")
    parser.add_argument("--package", choices=("std", "shlex"), action="append")
    parser.add_argument("--no-sync", action="store_true",
                        help="skip Rustle file fsync for a separate development-mode comparison")
    prewrite = os.getenv("RUSTLE_PREWRITE", "0")
    if prewrite not in ("0", "1"):
        parser.error("expected RUSTLE_PREWRITE=0 or 1")
    parser.add_argument("--prewrite", action="store_true", default=prewrite == "1",
                        help="prepare the next link image off the edit path")
    parser.add_argument("--timings", action="store_true", help="report phase and publication latency distributions")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    opts = parser.parse_args()
    if not 1 <= opts.n <= 799:
        parser.error("expected 1..799 edits")
    if opts.prewrite and opts.no_sync:
        parser.error("--prewrite requires synchronized publication")
    runs = comparisons(opts, os.getenv("GITHUB_REF", ""))
    for name in opts.package or ("std", "shlex"):
        for options in runs:
            measure(options, name)
