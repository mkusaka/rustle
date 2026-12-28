#!/usr/bin/env python3
"""Check x86-64 CPU presets and native detection without running high-ISA binaries."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

BASE = {"fxsr", "sse", "sse2", "x87"}
V2 = BASE | {"cmpxchg16b", "lahfsahf", "popcnt", "sse3", "ssse3", "sse4.1", "sse4.2"}
V3 = V2 | {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "lzcnt", "movbe", "xsave"}
V4 = V3 | {"avx512bw", "avx512cd", "avx512dq", "avx512f", "avx512vl"}

# Build the detector for the baseline. A native build could constant-fold
# detection based on the very same target features we want to check.
NATIVE = {"cmpxchg16b", "avx2", "f16c", "movbe", "xsave", "avx512bw", "avx512cd"}
DETECT = """
use std::arch::x86_64::__cpuid;
fn main() {
    macro_rules! detect {
        ($($name:tt),*) => {
            $(if std::is_x86_feature_detected!($name) { println!($name); })*
        }
    }
    detect!(FEATURES);
    if __cpuid(0x8000_0000).eax >= 0x8000_0001 && __cpuid(0x8000_0001).ecx & 1 != 0 {
        println!("lahfsahf");
    }
}
"""


RMW = """
#![feature(core_intrinsics)]
#![allow(internal_features)]
use core::intrinsics::{atomic_xadd, AtomicOrdering::SeqCst};
fn main() {
    let mut value = 0u128;
    unsafe { atomic_xadd::<_, _, { SeqCst }>(&mut value, 1u128); }
    assert_eq!(value, 1);
}
"""


def check(compiler, backend):
    cmd = [compiler.resolve(strict=True)]
    if backend:
        cmd.append(f"-Zcodegen-backend={backend.resolve(strict=True)}")
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")

    def cfg(cpu, *extra):
        output = subprocess.check_output([*cmd, f"-Ctarget-cpu={cpu}", *extra, "--print", "cfg"],
                                         text=True, env=env, timeout=60)
        return set(re.findall(r'^target_feature="([^"]+)"$', output, re.M))

    for cpu, expected, extra in (
        ("x86-64", BASE, ()),
        ("x86-64-v2", V2, ()),
        ("x86-64-v3", V3, ()),
        ("x86-64-v4", V4, ()),
        ("x86-64-v4", V3, ("-Ctarget-feature=-avx512f",)),
        ("x86-64-v3", V3 - {"cmpxchg16b", "movbe", "xsave", "f16c"},
         ("-Ctarget-feature=-cmpxchg16b,-movbe,-xsave,-f16c",)),
        ("x86-64-v2", V2 | {"avx", "avx2"}, ("-Ctarget-feature=+avx2",)),
    ):
        actual = cfg(cpu, *extra)
        if actual != expected:
            raise SystemExit(f"Unexpected cfg for {cpu} {extra}: missing {sorted(expected - actual)}, "
                             f"extra {sorted(actual - expected)}")
    presets = Path(__file__).with_name("cpu-presets.txt").read_text().splitlines()
    for line in presets:
        aliases, features = line.split(": ")
        for cpu in aliases.split():
            if cpu in {"haswell", "znver3", "znver5", "sapphirerapids", "skylake_avx512"}:
                expected = set(features.split())
                if cfg(cpu) != expected:
                    raise SystemExit(f"Unexpected target features for {cpu}")

    with tempfile.TemporaryDirectory() as folder:
        binary = Path(folder) / "detect"
        subprocess.run([*cmd, "--edition=2024", "-Ctarget-cpu=x86-64", "-Clinker=gcc",
                        "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-o", binary, "-"],
                       env=env, input=DETECT.replace("FEATURES", ", ".join(f'"{f}"' for f in sorted(NATIVE))),
                       cwd=folder, text=True, check=True, timeout=180)
        detected = set(subprocess.check_output([binary], text=True, env=env, timeout=30).splitlines())
        actual = cfg("native") & (NATIVE | {"lahfsahf"})
        if actual != detected:
            raise SystemExit(f"Native cfg differs from CPU detection for {sorted(actual ^ detected)}")

        if backend:
            # Explicitly disable a feature normally included in v2. The
            # backend must reject the RMW before CLIF instruction selection.
            obj = Path(folder) / "rmw.o"
            result = subprocess.run(
                [*cmd, "--edition=2024", "-Ctarget-cpu=x86-64-v2", "-Ctarget-feature=-cmpxchg16b",
                 "--emit=obj", "-o", obj, "-"],
                cwd=folder, env=env, input=RMW, text=True, capture_output=True, timeout=180)
            message = "128-bit atomic read-modify-write requires -Ctarget-feature=+cmpxchg16b"
            if (result.returncode != 1 or obj.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit("Expected a compile error for 128-bit RMW without CMPXCHG16B")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rustc", type=Path)
    parser.add_argument("backend", type=Path, nargs="?", help="omit for the compiler's default backend")
    args = parser.parse_args()
    check(args.rustc, args.backend)
