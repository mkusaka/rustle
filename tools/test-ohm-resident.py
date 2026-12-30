#!/usr/bin/env python3
"""Run an edited program through the installed Ohm resident compiler."""
import argparse
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
TARGET = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()
REVISION = "0b38077174b1df40ae83c6f02897361f5af1d321"
MARKER = "rustle: cargo run exit status: 0, waiting for edits\n"


def outcome(watch, events, offset, expected, *, allow_quick=False):
    deadline = time.monotonic() + 120
    while watch.poll() is None and time.monotonic() < deadline:
        text = events.read_text(errors="replace")[offset:]
        if ", waiting for edits\n" in text:
            break
        time.sleep(0.05)
    else:
        raise SystemExit("Ohm resident watch stopped or timed out")
    lines = text.splitlines()
    if (not text.endswith(MARKER) or text.count(MARKER) != 1
            or [line for line in lines if line.startswith("value=")] != [f"value={expected}"]
            or lines.count("rustle: resident compiler status 0") != 1
            or "resident compiler unavailable" in text):
        raise SystemExit("Expected one fresh Ohm resident compilation and run")
    rows = [json.loads(line[8:]) for line in lines if line.startswith("rustle: {")]
    if (not rows or not all(r["backend"] == "cranelift" and r["llvm"] is False
                            and r["llvm_items"] == 0 and (allow_quick or r["rattle_functions"] == 0)
                            for r in rows)
            or not any(r["cranelift_items"] > 0 for r in rows)):
        raise SystemExit("Unexpected resident code generation")
    return offset + len(text)


def audit_worker(logs, worker, driver, plugins):
    # The listener links rustc_driver once. Its forked children inherit
    # glibc's open trace file but each loads the two backends in its own PID.
    runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))["audit_loader"](logs, strict=True)
    listeners = 0
    launched_cli = False
    for trace in logs.glob("loader.*"):
        loads = {}
        listener = None
        for line in trace.read_text(errors="replace").splitlines():
            pid, _, event = line.partition(":")
            event = event.strip()
            if event.startswith("initialize program: "):
                name = Path(event.removeprefix("initialize program: "))
                if name.name == "cargo-rustle":
                    # Cargo may set argv[0] to the basename on the isolated PATH.
                    if name not in (worker.with_name("cargo-rustle"), Path("cargo-rustle")):
                        raise SystemExit("Unexpected Cargo subcommand executable")
                    launched_cli = True
                if name.name == "rustle-rustc":
                    if name.resolve() != worker or trace.name != f"loader.{pid.strip()}":
                        raise SystemExit("Unexpected resident worker executable")
                    listener = pid.strip()
                    listeners += 1
            if event.startswith("calling init: "):
                path = Path(event.removeprefix("calling init: "))
                if path.name.startswith("librustc_"):
                    loads.setdefault(pid.strip(), set()).add(path.resolve())
        if listener is not None:
            if driver not in loads.pop(listener, set()):
                raise SystemExit("Resident worker did not load the staged Ohm driver")
            if sum(plugins <= paths for paths in loads.values()) != 2:
                raise SystemExit("Expected two resident children loading both staged backends")
    if not launched_cli:
        raise SystemExit("Missing installed cargo-rustle invocation")
    if listeners != 1:
        raise SystemExit("Expected one persistent Ohm compiler worker")


def exercise(cargo, tmp, env, *, allow_quick=False):
    project = tmp / "project"
    (project / "Cargo.toml").write_text('[package]\nname="resident_probe"\nversion="0.1.0"\nedition="2024"\n')
    (project / "Cargo.lock").write_text('version = 4\n[[package]]\nname = "resident_probe"\nversion = "0.1.0"\n')
    source = project / "src/main.rs"
    program = 'fn main() { println!("value={}", std::hint::black_box(40) + 2); }\n'
    source.write_text(program)
    env.update(LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(tmp / "logs/loader"))
    events = tmp / "events"
    with events.open("w") as output:
        watch = subprocess.Popen([*cargo, "watch", "--run", "--offline", "--locked"],
                                 cwd=project, env=env, stdout=output, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            offset = outcome(watch, events, 0, 42, allow_quick=allow_quick)
            edit = tmp / "edit.rs"
            edit.write_text(program.replace("+ 2", "+ 3"))
            edit.replace(source)
            outcome(watch, events, offset, 43, allow_quick=allow_quick)
        finally:
            if watch.poll() is None:
                os.killpg(watch.pid, signal.SIGTERM)
            watch.wait(timeout=15)


def check_registered(host, product, tmp):
    # The rustup shim clears inherited toolchain settings on activation.
    # It must preserve the resident request and select the paired listener.
    lib = host / "lib/rustlib" / TARGET
    clif, = (lib / "codegen-backends").glob("librustc_codegen_cranelift*.so")
    driver, = (host / "lib").glob("librustc_driver*.so")
    for name in ("cargo", "logs", "project/src"):
        (tmp / name).mkdir(parents=True)
    env = dict(os.environ, CARGO_HOME=str(tmp / "cargo"), CARGO_TARGET_DIR=str(tmp / "target"),
               CARGO_BUILD_BUILD_DIR=str(tmp / "target"), CARGO_PROFILE_DEV_DEBUG="0",
               CARGO_INCREMENTAL="0", RUSTLE_RESIDENT="1", RUSTLE_MODE="oneshot", RUSTLE_TRACE="1")
    exercise(["cargo", "+rustle"], tmp, env, allow_quick=TARGET.startswith("x86_64-"))
    audit_worker(tmp / "logs", product / "rustle-rustc", driver,
                 {product / "librustc_codegen_rustle.so", clif})
    print("Registered resident watch passed both builds with one staged worker")


def check(host, tmp):
    lib = host / "lib/rustlib" / TARGET
    clif, = (lib / "codegen-backends").glob("librustc_codegen_cranelift*.so")
    driver, = (host / "lib").glob("librustc_driver*.so")
    plugin = host / "lib/rustle/librustc_codegen_rustle.so"
    for name in ("cargo", "cargo-rustle", "rustc", "rustle-rustc"):
        tool = host / "bin" / name
        if tool.is_symlink() or not tool.is_file() or not os.access(tool, os.X_OK):
            raise SystemExit("Missing installed Ohm tool")
    guard = tmp / "guard"
    runpy.run_path(str(ROOT / "tools/audit-native.py"))["guard_path"](guard)
    for name in ("home", "cargo", "logs", "project/src"):
        (tmp / name).mkdir(parents=True)
    env = dict(HOME=str(tmp / "home"), PATH=f"{host}/bin:{guard}:/usr/bin:/bin", LC_ALL="C",
               LD_LIBRARY_PATH=f"{host}/lib:{lib}/lib", RUSTC_BOOTSTRAP="1",
               CARGO_HOME=str(tmp / "cargo"), CARGO_TARGET_DIR=str(tmp / "target"),
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_INCREMENTAL="0", RUSTLE_ENGINE="cranelift",
               RUSTLE_RESIDENT="1", RUSTLE_CLIF_ONLY="1", RUSTLE_MODE="oneshot", RUSTLE_TRACE="1",
               RUSTLE_SYSROOT=str(host), RUSTLE_BACKEND=str(plugin),
               RUSTLE_CLIF_BACKEND=str(clif))
    version = subprocess.check_output([host / "bin/rustc", "-vV"], env=env, stderr=subprocess.PIPE, timeout=30)
    if (version != Path(str(clif) + ".rustc-version").read_bytes()
            or f"commit-hash: {REVISION}" not in version.decode().splitlines()):
        raise SystemExit("Unexpected staged Ohm compiler identity")
    exercise([host / "bin/cargo", "rustle"], tmp, env)
    if (guard / "called").exists() or (guard / "llvm-called").exists():
        raise SystemExit("Unexpected Ohm toolchain fallback")
    audit_worker(tmp / "logs", host / "bin/rustle-rustc", driver, {plugin, clif})
    print("Ohm resident watch passed both builds with one staged worker")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    parser.add_argument("--registered", type=Path, metavar="PRODUCT")
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            host = args.driver.resolve(strict=True)
            if args.registered:
                check_registered(host, args.registered.resolve(strict=True), Path(tmp).resolve())
            else:
                check(host, Path(tmp).resolve())
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Resident watch or loader audit failed") from None
