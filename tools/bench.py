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


def measure(root, count, mode, ohm):
    env = dict(os.environ)
    for key in ("RUSTLE_TOOLCHAIN", "RUSTLE_OHM_MIR", "RUSTC_WRAPPER", "RUSTFLAGS",
                "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_DIR"):
        env.pop(key, None)
    env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
               RUSTLE_SOCKET=str(root / "ipc" / "d"), RUSTLE_TRACE="1",
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_DEV_PANIC="abort")
    cmd = ["cargo", "+ohm" if ohm else NIGHTLY]
    if mode == "llvm":
        env["RUSTFLAGS"] = "-Clink-arg=-nostartfiles"
    else:
        cmd.append("rustle")
        env["RUSTLE_MODE"] = mode
        if ohm:
            env["RUSTLE_OHM_MIR"] = "1"
    cmd += ["run", "--quiet", "--offline", "--target", "x86_64-unknown-linux-gnu"]
    (root / "src").mkdir()
    (root / "Cargo.toml").write_text('[package]\nname="editbench"\nversion="0.0.0"\nedition="2021"\n')
    timings, traces = [], []
    try:
        for i in range(count + 2):
            mask = 3 if i % 2 == 0 else 2
            text = (NATIVE if mode == "llvm" else BRIDGE) + """
#[inline(never)]
fn choose(x: u8) -> u8 { if x > 9 { x ^ MASK } else { x } }
pub fn entry() -> u8 { choose(41) }
""".replace("MASK", str(mask))
            (root / "src/main.rs").write_text(text)
            start = time.monotonic_ns()
            proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=60)
            elapsed = (time.monotonic_ns() - start) / 1e6
            if proc.returncode != (41 ^ mask):
                raise RuntimeError(f"{mode}: unexpected exit {proc.returncode}: {proc.stderr}")
            if i == 0:
                cold = elapsed
            if i >= 2:
                timings.append(elapsed)
                traces.extend(json.loads(line[8:]) for line in proc.stderr.splitlines()
                              if line.startswith("rustle: {"))
        if mode == "daemon" and (len(traces) != count or any(
                t["sent"] != 1 or t["reused"] != 1 or t["link"] != "incremental" for t in traces)):
            raise RuntimeError(f"incremental path not exercised: {traces[:1]}")
        phases = {k: round(statistics.median(t[k] for t in traces) / 1e6, 3)
                  for k in ("compile_ns", "link_ns", "publish_ns") if traces}
        phases = {k.removesuffix("_ns"): v for k, v in phases.items()}
        print(json.dumps(dict(mode=mode, cold_ms=round(cold, 2), median_phase_ms=phases, frontend="ohm" if ohm else "nightly", samples=count,
                              median_ms=round(statistics.median(timings), 2),
                              p95_ms=round(sorted(timings)[math.ceil(.95 * count)-1], 2),
                              patch_count=sum(t["publish"] == "patch" for t in traces),
                              sample_trace=traces[-1:])), flush=True)
    finally:
        if mode == "daemon":
            subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"], env=env,
                           stdout=subprocess.DEVNULL, timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", type=int, default=30)
    parser.add_argument("--ohm", action="store_true")
    options = parser.parse_args()
    if options.n <= 0:
        parser.error("expected a positive sample count")
    for name in ("llvm", "oneshot", "daemon"):
        with tempfile.TemporaryDirectory() as tmp:
            measure(Path(tmp), options.n, name, options.ohm)
