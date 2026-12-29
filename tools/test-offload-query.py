#!/usr/bin/env python3
"""Exercise the OpenMP query ABI, host manifest and unavailable transforms."""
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
        # The host pass runs before backend codegen and writes a list of
        # kernel instances. Use a real kernel attribute and no runtime.
        metadata = [*cmd, "-Zunstable-options", "-Csymbol-mangling-version=v0",
                    "--crate-type=lib", "--crate-name", "host_probe"]
        kernel = """#![feature(gpu_offload)]
#[core::offload::offload_kernel]
pub fn rustle_manifest_kernel(value: u32) { let _ = value; }
"""
        empty = Path(folder) / "empty.manifest"
        populated = Path(folder) / "kernels.manifest"
        for path, src in ((empty, "pub fn plain() {}"), (populated, kernel)):
            result = run([*metadata, "--emit=metadata", f"-Zoffload=HostMetadata={path.name}", "-"],
                         src)
            if result.returncode or not path.is_file() or (Path(folder) / "host_probe.o").exists():
                raise SystemExit("Host-only offload manifest emission failed")
        if (populated.stat().st_size <= empty.stat().st_size
                or b"rustle_manifest_kernel" not in populated.read_bytes()):
            raise SystemExit("Host-only offload manifest lost its kernel")

        for emit, settings in (
            ("metadata", ["HostMetadata="]),
            ("metadata", ["HostMetadata=a", "HostMetadata=b"]),
            ("metadata", ["HostMetadata=a,Device"]),
            ("metadata", ["Test"]),
            ("metadata", ["Host=a"]),
            ("metadata", ["Device"]),
            ("metadata,obj", ["HostMetadata=a"]),
            ("link", ["HostMetadata=a"]),
        ):
            flags = ["-Zoffload=" + value for value in settings]
            result = run([*metadata, "--emit=" + emit, *flags, "-"], "pub fn plain() {}")
            if (result.returncode != 1 or "-Zoffload is not supported" not in result.stderr
                    or any((Path(folder) / name).exists() for name in ("a", "b", "host_probe.o"))):
                raise SystemExit("Expected rejection before offload output was written")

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
