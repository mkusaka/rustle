#!/usr/bin/env python3
"""Exercise the OpenMP query ABI and direct unsupported intrinsic diagnostics."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

HEADER = """#![feature(core_intrinsics)]
#![allow(internal_features)]
"""

QUERY = HEADER + """
fn main() {
    assert_eq!(core::intrinsics::offload_get_num_devices(), 0);
    assert_eq!(core::intrinsics::offload_get_num_devices(), 37);
}
"""

REJECT = {
    "offload": """
fn kernel() -> u64 { 7 }
pub fn invoke() -> u64 {
    core::intrinsics::offload(kernel, [1; 3], [1; 3], 0, -1, ())
}
""",
    "autodiff": """
fn square(x: f64) -> f64 { x * x }
pub fn derivative(x: f64) -> f64 {
    core::intrinsics::autodiff(square, derivative, (x,))
}
""",
}


def check(compiler, backend):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024"]
    with tempfile.TemporaryDirectory() as folder:
        def run(args, source=""):
            return subprocess.run(args, cwd=folder, env=env, text=True, input=source,
                                  capture_output=True, timeout=120)

        # A deterministic provider verifies the C symbol and repeated calls
        # without requiring an OpenMP installation or any offload hardware.
        provider_obj = Path(folder) / "provider.o"
        provider = "int omp_get_num_devices(void) { static int n; return n++ ? 37 : 0; }"
        if run(["gcc", "-x", "c", "-c", "-", "-o", provider_obj], provider).returncode:
            raise SystemExit("Could not compile OpenMP query test provider")
        for level in ("0", "3"):
            build = run([*cmd, "-Clinker=gcc", "-Clinker-features=-lld",
                         "-Clink-arg=-fuse-ld=bfd", f"-Clink-arg={provider_obj}",
                         f"-Copt-level={level}", "-o", "query", "-"], QUERY)
            if build.returncode or run(["./query"]).returncode:
                raise SystemExit(f"OpenMP query ABI check failed at opt-level {level}")
        for name, source in REJECT.items():
            obj = Path(folder) / f"{name}.o"
            result = run([*cmd, "--crate-type=lib", "-Zmir-opt-level=0",
                          "--emit=obj", "-o", obj, "-"], HEADER + source)
            message = f"Cranelift does not support the {name} intrinsic"
            if (result.returncode != 1 or obj.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit(f"Expected clean rejection of {name} without an object")


if __name__ == "__main__":
    check(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
