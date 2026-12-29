#!/usr/bin/env python3
"""Run unmodified shlex through installed Ohm cargo rustle test, optionally comparing nightly."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tarfile
import tempfile

TOOLS = Path(__file__).resolve().parent
HOST = runpy.run_path(str(TOOLS / "bench-ohm-host.py"))
VERIFY = runpy.run_path(str(TOOLS / "verify-cranelift.py"))
require = HOST["require"]
invoke = HOST["invoke"]
VERSION, CHECKSUM, _ = HOST["BENCH"]["PACKAGES"]["shlex"]


def snapshot(work, cargo, env):
    lookup = HOST["BENCH"]["package"]
    try:
        archive = lookup("shlex", work, os.environ, False)
    except RuntimeError:
        # Neither test host sees the download cache.
        fetch = dict(env, CARGO_HOME=str(work / "fetch-home"))
        invoke(work, [cargo, "info", f"shlex@{VERSION}"], fetch, "fetch shlex")
        archive = lookup("shlex", work, fetch, False)
    data = archive.read_bytes()
    require(hashlib.sha256(data).hexdigest() == CHECKSUM, "shlex checksum mismatch")
    return data


def results(stdout, source, target):
    tests = []
    summaries = []
    built = False
    for line in stdout.splitlines():
        if line.startswith(b'{"reason":'):
            event = json.loads(line)
            if event["reason"] == "compiler-artifact" and event["profile"]["test"]:
                exe = Path(event["executable"])
                require(not event["fresh"] and event["target"]["name"] == "shlex" and
                        Path(event["target"]["src_path"]).resolve() == source / "src/lib.rs" and
                        exe.is_file() and exe.resolve().is_relative_to(target),
                        "unexpected shlex test executable")
                built = True
        elif match := re.fullmatch(rb"test (.+) \.\.\. (ok|ignored.*)", line):
            name, outcome = match.groups()
            tests.append((name.removeprefix(os.fsencode(source) + b"/"), outcome))
        elif match := re.match(rb"test result: ok\. (\d+) passed; 0 failed; (\d+) ignored;", line):
            summaries.append(tuple(map(int, match.groups())))
    count = VERIFY["EXPECTED"]["shlex"]
    require(built and summaries == [(count - 1, 0), (1, 0)] and
            len({name for name, _ in tests}) == len(tests) == count and
            all(outcome == b"ok" for _, outcome in tests) and
            any(b"src/bytes.rs" in name and b"(line " in name for name, _ in tests),
            "missing shlex unit tests or byte-string doctest")
    return sorted(tests)


def audit(logs, root, plugin, clif, stderr):
    VERIFY["audit_loader"](logs, strict=True)
    programs = set()
    loaded = set()
    for path in logs.glob("loader.*"):
        with path.open(errors="replace") as lines:
            for line in lines:
                if "initialize program:" in line:
                    programs.add(Path(line.split("initialize program:", 1)[1].strip()))
                if "calling init:" in line:
                    loaded.add(Path(line.split("calling init:", 1)[1].strip()).resolve())
    for name in ("cargo-rustle", "rustdoc"):
        require({root / "bin" / name, Path(name)} & programs, f"missing installed {name}")
    require(any(p.name == "rust_out" for p in programs) and b"rustle-clif: rustdoc" in stderr,
            "missing Rustle doctest execution")
    require({plugin.resolve(), clif.resolve()} <= loaded, "missing installed Ohm backends")
    traces = [json.loads(line[8:]) for line in stderr.splitlines() if line.startswith(b"rustle: {")]
    require(traces and all(t["hosted"] and t["backend"] == "cranelift" and
                           t["llvm"] is False and t["llvm_items"] == t["rattle_functions"] == 0
                           for t in traces) and sum(t["cranelift_items"] for t in traces) > 0,
            "expected hosted Cranelift code generation only")


def suite(work, root, host, data, plugin=None):
    cargo, env = host
    mode = "ohm" if plugin else "nightly"
    target = work / f"target-{mode}"
    env = dict(env, CARGO_TARGET_DIR=str(target), CARGO_PROFILE_TEST_DEBUG="0", CARGO_INCREMENTAL="0")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(work / mode, filter="data")
    source = work / mode / f"shlex-{VERSION}"
    command = [cargo]
    if plugin:
        # Force the public CLI to select its own compiler and rustdoc wrappers.
        for key in ("RUSTC", "CARGO_ENCODED_RUSTFLAGS", "RUSTLE_HOSTED"):
            del env[key]
        logs = work / "logs"
        logs.mkdir()
        env.update(RUSTLE_BACKEND=str(plugin), RUSTLE_SYSROOT=str(root),
                   RUSTLE_CLIF_ONLY="1", RUSTLE_MODE="oneshot",
                   LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"))
        if not (root / "bin/rustle-cli.py").is_file():
            env["RUSTLE_ROOT"] = str(TOOLS.parent)
        command.append("rustle")
    else:
        env["RUSTDOC"] = str(root / "bin/rustdoc")
        env["CARGO_ENCODED_RUSTDOCFLAGS"] = env["CARGO_ENCODED_RUSTFLAGS"]
    command += ["test", "--frozen", "--target", HOST["TARGET"],
                "--message-format=json-render-diagnostics", "--", "--format=pretty", "--color=never"]
    result, _ = invoke(source, command, env, f"{mode} shlex test")
    if plugin:
        audit(logs, root, plugin, Path(env["RUSTLE_CLIF_BACKEND"]), result.stderr)
    return results(result.stdout, source, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    parser.add_argument("nightly", type=Path, nargs="?")
    args = parser.parse_args()
    root = args.driver.resolve(strict=True)
    plugin = root / "lib/rustle/librustc_codegen_rustle.so"
    cli = root / "bin/cargo-rustle"
    with cli.open("rb") as binary:
        require(os.access(cli, os.X_OK) and binary.read(4) == b"\x7fELF", "expected native cargo-rustle")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        host = HOST["host"](root, plugin, work)
        data = snapshot(work, *host)
        tests = suite(work, root, host, data, plugin)
        if args.nightly:
            nightly = args.nightly.resolve(strict=True)
            control = suite(work, nightly, HOST["host"](nightly, None, work), data)
            require(tests == control, "shlex names or outcomes differ from nightly LLVM")
    suffix = " and matched nightly LLVM" if args.nightly else ""
    print(f"Ohm cargo rustle test passed shlex {VERSION} ({len(tests) - 1} unit tests, 1 doctest){suffix}")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, tarfile.TarError):
        raise SystemExit("invalid Ohm shlex inputs or test output") from None
