#!/usr/bin/env python3
"""Repeat real source edits in a disposable Cargo package, including process launch."""
import argparse
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
NIGHTLY = "+nightly-2026-11-13"
NATIVE = """#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }

#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    let status = entry() as usize;
    unsafe { core::arch::asm!("syscall", in("rax") 60usize, in("rdi") status, options(noreturn)) }
}
"""
BRIDGE = """#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
"""


def cases(size):
    # All functions are reachable. Only the constant in choose changes.
    helpers = "".join(f"#[inline(never)]\nfn f{i}(x: u8) -> u8 {{ x ^ {i % 256} }}\n"
                      for i in range(size - 2))
    calls = "".join(f"let x = f{i}(x);\n" for i in range(size - 2))
    adjust = 0
    for i in range(size - 2):
        adjust ^= i % 256
    for mask in (3, 2):
        yield (helpers + f"""
#[inline(never)]
fn choose(x: u8) -> u8 {{ if x > 9 {{ x ^ {mask} }} else {{ x }} }}
pub fn entry() -> u8 {{
    let x = choose(41);
    {calls}x
}}
""", 41 ^ mask ^ adjust)


def measure(root, options, mode):
    count, ohm = options.n, options.ohm
    env = dict(os.environ)
    for key in ("RUSTLE_TOOLCHAIN", "RUSTLE_OHM_MIR", "RUSTC_WRAPPER", "RUSTFLAGS",
                "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_DIR", "RUSTLE_ENGINE", "RUSTLE_MIR_OUT"):
        env.pop(key, None)
    env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
               RUSTLE_SOCKET=str(root / "ipc" / "d"), RUSTLE_TRACE="1",
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_DEV_PANIC="abort")
    cmd = ["cargo", "+ohm" if ohm else NIGHTLY]
    resident = mode in ("daemon", "direct-daemon")
    if mode == "llvm":
        env["RUSTFLAGS"] = "-Clink-arg=-nostartfiles"
    else:
        if options.standalone:
            cmd = [str(ROOT / "bin/cargo-rustle")]
            env["RUSTUP_TOOLCHAIN"] = "ohm" if ohm else NIGHTLY[1:] + "-x86_64-unknown-linux-gnu"
        else:
            cmd.append("rustle")
        env["RUSTLE_MODE"] = "daemon" if resident else "oneshot"
        if mode.startswith("direct"):
            env["RUSTLE_ENGINE"] = "direct"
        if ohm:
            env["RUSTLE_OHM_MIR"] = "1"
    cmd += ["run", "--quiet", "--offline", "--target", "x86_64-unknown-linux-gnu"]
    if mode == "llvm" and options.ohm_no_defaults:
        cmd.append("-Zohm-defaults=no")
    (root / "src").mkdir()
    (root / "Cargo.toml").write_text('[package]\nname="editbench"\nversion="0.0.0"\nedition="2021"\n')
    timings, traces = [], []
    changes = list(cases(options.functions))
    prefix = NATIVE if mode == "llvm" else BRIDGE
    try:
        for i in range(count + 2):
            text, expected = changes[i % 2]
            (root / "src/main.rs").write_text(prefix + text)
            yield
            start = time.monotonic_ns()
            proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=60)
            elapsed = (time.monotonic_ns() - start) / 1e6
            if proc.returncode != expected or (expected == 101 and "error:" in proc.stderr):
                raise RuntimeError(f"{mode}: unexpected exit {proc.returncode}: {proc.stderr}")
            if i == 0:
                cold = elapsed
            if i >= 2:
                timings.append(elapsed)
                traces.extend(json.loads(line[8:]) for line in proc.stderr.splitlines()
                              if line.startswith("rustle: {"))
        if mode != "llvm" and len(traces) != count:
            raise RuntimeError("missing Rustle traces")
        if mode.startswith("direct") and not all(t.get("direct_mir") for t in traces):
            raise RuntimeError("native direct MIR path not exercised")
        if resident and any(
                t["sent"] != 1 or t["reused"] != options.functions - 1 or t["link"] != "incremental" or t["publish"] != "patch" for t in traces):
            raise RuntimeError(f"incremental path not exercised: {traces[:1]}")
        if mode == "direct-daemon" and not all("kept_patch" in t for t in traces):
            raise RuntimeError("missing Quick counters")
        phases = {k: round(statistics.median(t[k] for t in traces) / 1e6, 3)
                  for k in ("compile_ns", "link_ns", "publish_ns", "mir_ns", "manifest_ns",
                            "connect_ns", "transport_ns") if traces and all(k in t for t in traces)}
        phases = {k.removesuffix("_ns"): v for k, v in phases.items()}
        print(json.dumps(dict(mode=mode, functions=options.functions, standalone=bool(options.standalone and mode != "llvm"),
                              sync=env.get("RUSTLE_SYNC","1") != "0" if mode != "llvm" else None,
                              ohm_defaults=bool(ohm and mode == "llvm" and not options.ohm_no_defaults),
                              cold_ms=round(cold, 2), median_phase_ms=phases, frontend="ohm" if ohm else "nightly", samples=count,
                              median_ms=round(statistics.median(timings), 2),
                              p95_ms=round(sorted(timings)[math.ceil(.95 * count)-1], 2),
                              patch_count=sum(t["publish"] == "patch" for t in traces),
                              quick_patch_count=sum(bool(t.get("kept_patch")) for t in traces),
                              sample_trace=traces[-1:],
                              **({"times_ms": timings} if options.raw else {}))), flush=True)
    finally:
        if resident:
            subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"], env=env,
                           stdout=subprocess.DEVNULL, timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", type=int, default=30)
    parser.add_argument("--ohm", action="store_true")
    parser.add_argument("--ohm-no-defaults", action="store_true",
                        help="use Ohm with -Zohm-defaults=no on both sides")
    parser.add_argument("--functions", type=int, default=2)
    parser.add_argument("--standalone", action="store_true",
                        help="invoke cargo-rustle directly, still running Cargo")
    parser.add_argument("--mir", action="store_true", help="include direct MIR adapter")
    parser.add_argument("--raw", action="store_true", help="include each elapsed time")
    options = parser.parse_args()
    if options.ohm_no_defaults:
        options.ohm = True
    if options.n <= 0 or options.functions < 2:
        parser.error("expected a positive sample count and at least two functions")
    # Interleave samples and rotate the leading mode to distribute machine load.
    with tempfile.TemporaryDirectory() as tmp:
        modes = []
        try:
            names = ["llvm", "oneshot", "daemon"]
            if options.mir:
                names.extend(("direct", "direct-daemon"))
            for name in names:
                root = Path(tmp) / name
                root.mkdir()
                run = measure(root, options, name)
                modes.append(run)
                next(run)
            for i in range(options.n + 2):
                for run in modes:
                    next(run, None)
                modes.append(modes.pop(0))
        finally:
            for run in modes:
                run.close()
