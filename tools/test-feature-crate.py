#!/usr/bin/env python3
"""Check that +avx2 reaches a no_std memchr dependency via cargo rustle run."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AUDIT = runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))
TARGET = AUDIT["BENCH"]["TARGET"]
VERSION = "2.8.4"
CHECKSUM = "4566d79b1fa17cb1520b5ec00f8d8865b2121b8e2e27a6ebbac504f45d86eb36"

# Keep the registry dependency locked, including when populating a cold cache.
MANIFEST = f"""\
[package]
name = "memchr-probe"
version = "0.0.0"
edition = "2024"

[dependencies]
memchr = {{ version = "={VERSION}", default-features = false }}

[profile.dev]
debug = 0
incremental = false
"""
LOCK = f"""\
version = 4

[[package]]
name = "memchr"
version = "{VERSION}"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "{CHECKSUM}"

[[package]]
name = "memchr-probe"
version = "0.0.0"
dependencies = ["memchr"]
"""
PROBE = """
use memchr::arch::x86_64::avx2::memchr::One;

fn main() {
    // Without std, memchr cannot fall back to runtime CPU detection.
    let search = One::new(b'X').expect("AVX2 missing in no_std memchr");
    assert!(cfg!(target_feature = "avx2"));
    let mut data = [0u8; 129];
    data[128] = b'X';
    assert_eq!(search.find(&data), Some(128));
    println!("avx2-ok");
}
"""


def check(opts):
    # Check outside the target-feature-enabled program. In that program,
    # is_x86_feature_detected!("avx2") could be folded to true.
    flags = [line.split() for line in Path("/proc/cpuinfo").read_text().splitlines()
             if line.startswith("flags")]
    if not flags or any("avx2" not in cpu for cpu in flags):
        print(json.dumps(dict(package="memchr", skipped="host lacks AVX2")))
        return
    host = opts.host.resolve(strict=True)
    product = opts.portable.resolve(strict=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RUSTC", "RUSTLE_", "CARGO_BUILD_", "RUSTUP_TOOLCHAIN"))
           and k not in ("CARGO", "CARGO_ALIAS_RUSTLE", "CARGO_ENCODED_RUSTFLAGS",
                         "CARGO_TARGET_DIR", "RUSTDOC", "RUSTDOCFLAGS")}
    env.update(AUDIT_CARGO=str(host / "bin/cargo"), RUSTLE_ROOT=str(ROOT),
               RUSTLE_ENGINE="cranelift", RUSTLE_TRACE="1", RUSTFLAGS="-Ctarget-feature=+avx2",
               RUSTLE_MIR_ADAPTER=str(ROOT / "target/tools/rustle-mir-adapter"),
               RUSTLE_SYSROOT=str(product / "sysroot"),
               RUSTLE_BACKEND=str(product / "librustc_codegen_rustle.so"),
               PATH=os.pathsep.join(map(str, [product, host / "bin", env["PATH"]])),
               LD_LIBRARY_PATH=os.pathsep.join(map(str, [host / "lib",
                   host / "lib/rustlib" / TARGET / "lib"])))
    AUDIT["require"](shutil.which("cargo-rustle", path=env["PATH"]) == str(product / "cargo-rustle"),
                     "missing staged cargo-rustle")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "src").mkdir()
        (root / "src/main.rs").write_text(PROBE)
        (root / "Cargo.toml").write_text(MANIFEST)
        (root / "Cargo.lock").write_text(LOCK)
        if opts.fetch:
            result = subprocess.run([env["AUDIT_CARGO"], "fetch", "--locked", "--target", TARGET],
                                    cwd=root, env=env, capture_output=True, timeout=300)
            AUDIT["require"](not result.returncode, "failed to fetch locked memchr crate")
        stdout, row = AUDIT["run"](root, env, ["run"], strict=True)
        AUDIT["require"](stdout == "avx2-ok\n", "unexpected memchr probe output")
        print(json.dumps(dict(row, package=f"memchr-{VERSION}", no_std=True, avx2=True)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--fetch", action="store_true", help="populate Cargo's cache first")
    check(parser.parse_args())
