"""Check that rustc can load the entire staged Rust dependency graph in isolation."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def metadata_set(lib, crates):
    names = set()
    metadata = set()
    for archive in lib.glob("*.rlib"):
        match = re.fullmatch(r"lib(\w+)-[0-9a-f]+\.rlib", archive.name)
        if not match or match[1] in names or archive.is_symlink() or not archive.is_file():
            raise SystemExit("Unexpected staged archive")
        names.add(match[1])
        meta = archive.with_suffix(".rmeta")
        if meta.is_symlink() or not meta.is_file():
            raise SystemExit(f"Missing staged metadata for {match[1]}")
        metadata.add(meta)
    if not names or sorted(names) != sorted(crates) or metadata != set(lib.glob("*.rmeta")):
        raise SystemExit("Staged archive and metadata sets do not match the manifest")
    return metadata


def verify(root, rustc, backend):
    root = root.resolve(strict=True)
    manifest = json.loads((root / "rustle-sysroot.json").read_text())
    target, panic = manifest["target"], manifest["panic"]
    if target != "x86_64-unknown-linux-gnu" or panic not in ("unwind", "abort"):
        raise SystemExit("Unexpected staged platform or panic strategy")
    crates = manifest["crates"]
    expected = metadata_set(root / "lib/rustlib" / target / "lib", crates)
    # Let rustc check dependency identities and hashes in one invocation.
    # No linking: the probe imports both panic runtimes and selects neither.
    source = """#![no_std]
#![allow(internal_features)]
#![feature(rustc_private, stdarch_internal, panic_abort, panic_unwind, test)]
"""
    source += "".join(f"extern crate {name} as check_{name};\n" for name in crates)
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run(
            [rustc, f"-Zcodegen-backend={backend}", "--sysroot", root, "--target", target,
             f"-Cpanic={panic}", "--edition=2024", "--crate-name", "sysroot_check",
             "--crate-type=lib", "--emit=metadata,dep-info", "-Zbinary-dep-depinfo",
             "--out-dir", tmp, "-"],
            input=source, text=True, capture_output=True, timeout=120)
        if result.returncode:
            raise SystemExit("rustc could not resolve the staged crate graph")
        # Dep-info has a separate phony rule for every input. Reading those
        # avoids splitting paths with spaces in the main dependency line.
        lines = (Path(tmp) / "sysroot_check.d").read_text().splitlines()
        loaded = {Path(line[:-1].replace("\\ ", " ")) for line in lines if line.endswith(".rmeta:")}
        if loaded != expected:
            raise SystemExit("rustc did not load exactly the staged metadata files")
    print(f"Verified {len(expected)} staged crate pairs (panic={panic})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sysroot", type=Path)
    parser.add_argument("--rustc", default=os.environ.get("RUSTC", "rustc"))
    parser.add_argument("--backend", default=os.environ.get("RUSTLE_BUILD_CLIF", "cranelift"))
    args = parser.parse_args()
    verify(args.sysroot, args.rustc, args.backend)
