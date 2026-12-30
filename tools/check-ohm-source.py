#!/usr/bin/env python3
"""Check pinned Ohm compiler inputs, without modifying or building the checkout."""
import argparse
import functools
import hashlib
import json
import os
from pathlib import Path
import runpy
import re
import subprocess
import sys
import tempfile
import tomllib

TOOLS = Path(__file__).resolve().parent
REVISION = "0b38077174b1df40ae83c6f02897361f5af1d321"
HOST_LOCK_SHA256 = "8b9baf16552b359aedc044ba5bdf45c967de47492ab48b89062f52f9901df53b"
CLIF = "compiler/rustc_codegen_cranelift"
TRIPLE = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()


def require(ok, message):
    if not ok:
        raise SystemExit(message)


@functools.cache
def inputs():
    return json.loads((TOOLS / "ohm-inputs.json").read_text())


def read(source, path):
    source = Path(source)
    if not (source / ".git").exists() and (source / "compiler").is_dir():
        # Git archives omit commit objects. Verify each consumed input
        # against a file digest from the exact pinned source revision.
        expected = inputs().get(path)
        require(expected, "Unknown Ohm archive input")
        file = source / path
        require(file.is_file(), f"Missing Ohm archive input {path}")
        data = file.read_bytes()
        require(hashlib.sha256(data).hexdigest() == expected, f"Unexpected Ohm archive bytes for {path}")
        return data.decode()

    # Read immutable objects, ignoring local edits, replace refs and checkout
    # filters. Do not fetch missing objects from a partial clone.
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", source, "cat-file", "blob", f"{REVISION}:{path}"],
        env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"),
        capture_output=True, timeout=30)
    require(result.returncode == 0, f"Missing Ohm {REVISION[:8]} source object for {path}")
    return result.stdout.decode()


def version(lock):
    versions = [p["version"] for p in tomllib.loads(lock)["package"] if p["name"] == "cranelift-codegen"]
    require(len(versions) == 1, "Expected exactly one locked Cranelift codegen package")
    return versions[0]


def stage(source, root):
    for path in ("rustc_middle/src/queries.rs", "rustc_monomorphize/src/partitioning.rs",
                 "rustc_session/src/config.rs"):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(read(source, "compiler/" + path))
    for script, args in (("host-asm.py", ["--ohm-1.100.0-18"]), ("host-bitcode.py", [])):
        result = subprocess.run([sys.executable, TOOLS / script, root, *args],
                                cwd=root, capture_output=True, timeout=30)
        require(result.returncode == 0, f"Ohm compiler staging failed in {script}")
    code = (root / "rustc_monomorphize/src/partitioning.rs").read_text()
    require("cx.usage_map.used_items(*item)" in code and "rustle_asm_symbols(instance.def)" in code,
            "Ohm assembly symbol collection was not staged")


def wire(source, manifest):
    names = re.findall(r"^extern crate (rustc_\w+);", read(source, f"{CLIF}/src/lib.rs"), re.M)
    # The tail-call lint and link hook are added after manifest wiring.
    names.extend(("rustc_lint_defs", "rustc_metadata", "rustc_crate_store"))
    require("rustc_driver" in names and "rustc_codegen_llvm" not in names, "Unexpected compiler imports")
    # Verify that the standalone build can wire every compiler dependency
    # to this fork rather than resolving rustc_private from the seed.
    paths = []
    for name in names:
        package = tomllib.loads(read(source, f"compiler/{name}/Cargo.toml"))["package"]
        require(package["name"] == name, "Unexpected compiler dependency")
        paths.append(f'{name} = {{ path = "../{name}" }}')
    wired = manifest.replace("[dependencies]", "[dependencies]\n" + "\n".join(paths), 1)
    require(set(names) <= tomllib.loads(wired)["dependencies"].keys(), "Missing compiler path dependency")
    return names, wired


def check(source):
    require(read(source, "src/version").strip() == "1.100.0", "Unexpected Ohm release")
    seed = re.search(r"^compiler_version=(.+)$", read(source, "src/stage0"), re.M)
    require(seed and seed[1] == "1.99.0", "Unexpected upstream bootstrap compiler")
    main = tomllib.loads(read(source, "compiler/rustc/Cargo.toml"))
    require(main["package"]["name"] == "rustc-main" and "llvm" not in main["features"].get("default", []),
            "Expected rustc-main with optional LLVM")
    manifest = read(source, f"{CLIF}/Cargo.toml")
    cg = tomllib.loads(manifest)
    require(cg["lib"]["crate-type"] == ["dylib"] and {"inline_asm_sym", "unwinding"} <= cg["features"].keys(),
            "Unexpected Cranelift crate or build features")
    bootstrap = read(source, "src/bootstrap/src/core/build_steps/compile.rs")
    require('alias("cg_clif")' in bootstrap and "CFG_DEFAULT_CODEGEN_BACKEND" in bootstrap,
            "Missing Cranelift bootstrap support")
    imports, _ = wire(source, manifest)
    with tempfile.TemporaryDirectory() as tmp:
        stage(source, Path(tmp))
    locked = version(read(source, f"{CLIF}/Cargo.lock"))
    require(locked == cg["dependencies"]["cranelift-codegen"]["version"], "Unexpected Ohm CLIF lock")
    print(f"Ohm {REVISION[:8]} source checks passed. Upstream stage0 {seed[1]}.")
    print(f"Validated {len(imports)} compiler imports, assembly staging and bitcode diagnostics.")
    return locked


def check_seed(host):
    libs = os.pathsep.join(str(host / path) for path in ("lib", f"lib/rustlib/{TRIPLE}/lib"))
    env = dict(os.environ, LD_LIBRARY_PATH=libs)
    result = subprocess.run([host / "bin/rustc", "-vV"], capture_output=True, timeout=30, env=env)
    require(result.returncode == 0 and b"Cranelift version:" in result.stdout
            and b"LLVM version:" not in result.stdout and b"host: " + TRIPLE.encode() in result.stdout,
            "Expected a staged native Cranelift seed")
    print("Seed reports native Cranelift. Compiler compatibility has not been tested.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="local Ohm Rust Git repository or unpacked ohm-1.100.0-18 archive")
    parser.add_argument("--seed", type=Path, help="optionally inspect a staged Rustle host directory")
    parser.add_argument("--require-lock", action="store_true", help="fail on Cranelift lock version drift")
    args = parser.parse_args()
    locked = check(args.source)
    if args.seed:
        check_seed(args.seed.resolve())
    if args.require_lock:
        lock = (TOOLS / "ohm-host.lock").read_bytes()
        require(version(lock.decode()) == locked, "Ohm Cranelift lock version mismatch")
        require(hashlib.sha256(lock).hexdigest() == HOST_LOCK_SHA256,
                "Regenerate the pinned Ohm host lock and verify its graph")
        print(f"Verified the standalone Ohm host lock for Cranelift {locked}.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, KeyError):
        sys.exit("Could not inspect the pinned Ohm compiler prerequisites")
