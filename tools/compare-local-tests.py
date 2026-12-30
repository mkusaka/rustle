"""Compare libtest JSON from stock Cargo and Rustle in a trusted local crate.

Run after installing the pinned nightly and Rustle, with dependencies cached.
Requires a lockfile. Both runs execute the project's build scripts and tests.
The summary omits local paths, test names, compiler output and diagnostics.
A matched test failure still exits nonzero. This checks codegen traces, not
the compiler's own shared library dependencies.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile


TOOLCHAIN = "+nightly-2026-11-13"


def results(output):
    """Keep suite boundaries and duplicate names. Test order can vary."""
    suites = []
    totals = Counter(passed=0, failed=0, ignored=0, filtered_out=0)
    expected = None
    for line in output.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row["type"] == "report":
            continue  # rustdoc's aggregate compilation timing
        event = row["event"]
        if row["type"] == "suite" and event == "started" and expected is None:
            expected, cases, started = row["test_count"], [], Counter()
        elif row["type"] == "test" and expected is not None:
            name = row["name"]
            if event == "started":
                started[name] += 1
            elif event in ("ok", "failed", "ignored"):
                cases.append((name, event))
            elif event != "timeout":
                raise ValueError
        elif row["type"] == "suite" and event in ("ok", "failed") and expected is not None:
            counts = Counter(outcome for _, outcome in cases)
            if (expected != len(cases) or started != Counter(name for name, _ in cases)
                    or counts["ok"] != row["passed"] or counts["failed"] != row["failed"]
                    or counts["ignored"] != row["ignored"] or bool(row["failed"]) != (event == "failed")):
                raise ValueError
            suites.append((sorted(cases), row["filtered_out"]))
            for key in totals:
                totals[key] += row[key]
            expected = None
        else:
            raise ValueError
    if expected is not None or not suites:
        raise ValueError
    return suites, totals


def check_trace(stderr):
    rows = [json.loads(line[8:]) for line in stderr.splitlines() if line.startswith(b"rustle: {")]
    return bool(rows) and all(row["backend"] == "cranelift" and row["llvm"] is False for row in rows)


def run(root, output, args, rustle):
    env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_") or rustle}
    env.update(CARGO_TARGET_DIR=str(output), CARGO_BUILD_BUILD_DIR=str(output),
               CARGO_INCREMENTAL="0", CARGO_PROFILE_DEV_DEBUG="0", CARGO_TERM_COLOR="never")
    cmd = ["cargo", TOOLCHAIN]
    if rustle:
        env.update(RUSTLE_TRACE="1", RUSTLE_ENGINE="cranelift")
        cmd.append("rustle")
    cmd += ["test", "--locked", "--offline", "--no-fail-fast"]
    if args.scope:
        cmd.append(args.scope)
    if args.filter:
        cmd.append(args.filter)
    cmd += ["--", "-Zunstable-options", "--format=json"]
    with subprocess.Popen(cmd, cwd=root, env=env, start_new_session=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=args.timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise
    if rustle and not check_trace(stderr):
        raise ValueError
    suites, totals = results(stdout)
    if proc.returncode != (101 if totals["failed"] else 0):
        raise ValueError  # failed build or aborted test binary
    return suites, totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--filter")
    parser.add_argument("--timeout", type=int, default=600)
    scope = parser.add_mutually_exclusive_group()
    for flag in ("--lib", "--doc", "--tests", "--examples", "--workspace"):
        scope.add_argument(flag, dest="scope", action="store_const", const=flag)
    args = parser.parse_args()
    if args.filter and args.filter.startswith("-"):
        parser.error("expected a test name")
    outcome = {"matched": False}
    phase = "stock"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            stock, outcome["stock"] = run(args.root, Path(tmp) / "stock", args, False)
            phase = "rustle"
            candidate, outcome["rustle"] = run(args.root, Path(tmp) / "rustle", args, True)
            outcome["matched"] = stock == candidate
    except subprocess.TimeoutExpired:
        outcome["error"] = phase + "-timeout"
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        outcome["error"] = phase + "-incomplete"
    print(json.dumps(outcome, sort_keys=True))
    if not outcome["matched"] or outcome["rustle"]["failed"] or not outcome["rustle"]["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
