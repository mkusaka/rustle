#!/usr/bin/env python3
"""Enable offline Cargo -Zbuild-std only in the freshly built Ohm sysroot."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import tomllib

TOOLS = Path(__file__).resolve().parent
TARGET = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()
OHM = "0b38077174b1df40ae83c6f02897361f5af1d321"
DIGESTS = {
    "Cargo.toml": "b346ae33bd9648949894510a2bcc1d1f8b78c7301c3110e4a98b68bacd3b4584",
    "Cargo.lock": "45e36114b9fbeb1a778c470ea4e3a6e31b9ac2029de0d9a7077abac757ec0b29",
    "sysroot/Cargo.toml": "04a731424accfff9b85eaf29067f206e9c09323a8686a4fb346d5d8769242f2a",
}
PATCHED = "005592cefb55bf10fe5d4c6d209cd71e63a4025a01e340536d8cb46a31b10f2e"


def check(driver, *, prepared=False):
    driver = driver.resolve(strict=True)
    stamp = json.loads((driver / "rustle-sysroot.json").read_bytes())
    if (f"commit-hash: {OHM}" not in stamp["version"].splitlines()
            or stamp["target"] != TARGET or stamp["backend"] != "cranelift"
            or stamp["panic"] != "unwind" or not {"core", "std", "test", "proc_macro"} <= set(stamp["crates"])):
        raise SystemExit("Expected a staged Ohm Cranelift sysroot")
    # Never follow a link to a checkout or mutate a shared manifest.
    library = driver / "lib/rustlib/src/rust/library"
    for name, digest in DIGESTS.items():
        if prepared and name == "Cargo.toml":
            digest = PATCHED
        path = library / name
        if (path.resolve(strict=True) != path or path.stat().st_nlink != 1 or
                hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise SystemExit(f"Unexpected Ohm build-std input: {name}")
    for package in tomllib.loads((library / "Cargo.lock").read_text())["package"]:
        if "source" not in package:
            continue
        crate = library / "vendor" / (package["name"] + "-" + package["version"])
        manifest = crate / "Cargo.toml"
        if manifest.resolve(strict=True) != manifest:
            raise SystemExit("Expected local Ohm library dependencies")
        info = json.loads((crate / ".cargo-checksum.json").read_bytes())
        if (info["package"] != package["checksum"] or
                hashlib.sha256(manifest.read_bytes()).hexdigest() != info["files"]["Cargo.toml"]):
            raise SystemExit("Unexpected Ohm vendored manifest")
    return library


def prepare(driver):
    library = check(driver)
    # Cargo reads application config during build-std. Apply path patches
    # inside the standard library so ordinary project resolution is unaffected.
    patch = runpy.run_path(str(TOOLS / "stage-build-std.py"))["patched_manifest"]
    data = patch(library).encode()
    if hashlib.sha256(data).hexdigest() != PATCHED:
        raise SystemExit("Unexpected patched Ohm library workspace")
    with tempfile.TemporaryDirectory(dir=library) as tmp:
        output = Path(tmp) / "Cargo.toml"
        output.write_bytes(data)
        output.replace(library / "Cargo.toml")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    try:
        prepare(parser.parse_args().driver)
    except (OSError, ValueError, KeyError):
        raise SystemExit("Invalid staged Ohm build-std source tree") from None
