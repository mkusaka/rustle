#!/usr/bin/env python3
"""Exercise a real staged Ohm library after relocation with an empty Cargo cache."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import tomllib


TOOLS = Path(__file__).resolve().parents[1] / "tools"
STAGE = runpy.run_path(str(TOOLS / "stage-ohm-library.py"))


def check(source, library, cargo):
    lock = (source / "library/Cargo.lock").read_bytes()
    if (library / "Cargo.lock").read_bytes() != lock:
        raise SystemExit("Staged Ohm lock differs from the original")
    if STAGE["tree_id"](library / "backtrace").hex() != STAGE["BACKTRACE_TREE"]:
        raise SystemExit("Incorrect or incomplete backtrace source")
    packages = tomllib.loads(lock.decode())["package"]
    expected = {f"{p['name']}-{p['version']}": p["checksum"] for p in packages if "source" in p}
    vendor = library / "vendor"
    if not expected or {crate.name for crate in vendor.iterdir()} != set(expected):
        raise SystemExit("Vendor contents differ from the locked registry packages")
    for name, checksum in expected.items():
        crate = vendor / name
        info = json.loads((crate / ".cargo-checksum.json").read_bytes())
        if info["package"] != checksum or "Cargo.toml" not in info["files"]:
            raise SystemExit(f"Unexpected checksums for {name}")
        for path, digest in info["files"].items():
            if hashlib.sha256((crate / path).read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Modified vendored source for {name}")

    with tempfile.TemporaryDirectory() as tmp:
        # Match the build-sysroot.sh layout. Only the root vendor directory
        # is a Cargo source. The nested SIMD vendor module is ordinary code.
        overlay = Path(tmp) / "library"
        shutil.copytree(library, overlay,
                        ignore=lambda path, names: ["vendor"] if Path(path) == library else [])
        (overlay / "vendor").symlink_to(vendor, target_is_directory=True)
        simd = Path("portable-simd/crates/core_simd/src/vendor/x86.rs")
        if (overlay / simd).read_bytes() != (source / "library" / simd).read_bytes():
            raise SystemExit("Missing original core_simd vendor module")
        env = dict(os.environ, CARGO_HOME=str(Path(tmp) / "cargo"), CARGO_NET_OFFLINE="true")
        data = subprocess.check_output(
            [cargo, "metadata", "--format-version=1", "--frozen",
             "--manifest-path", "sysroot/Cargo.toml", "--features", "backtrace,panic-unwind"],
            cwd=overlay, env=env, timeout=180)
        metadata = json.loads(data)
        for package in metadata["packages"]:
            base = vendor if package["source"] else overlay
            if not Path(package["manifest_path"]).resolve().is_relative_to(base.resolve()):
                raise SystemExit("Cargo resolved a package outside the staged source")
        if (overlay / "Cargo.lock").read_bytes() != lock:
            raise SystemExit("Relocation changed the library lock")
    print(f"Verified {len(expected)} registry packages and offline Ohm sysroot metadata")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("library", type=Path)
    parser.add_argument("--cargo", type=Path, required=True, help="path to nightly-compatible Cargo")
    args = parser.parse_args()
    check(args.source.resolve(), args.library.resolve(), args.cargo.absolute())
