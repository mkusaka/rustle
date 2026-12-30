#!/usr/bin/env python3
"""Prepare the pinned Ohm library workspace for tools/build-sysroot.sh."""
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


# Git tree for library/ in Ohm 0b38077174b1df40ae83c6f02897361f5af1d321,
# its sole gitlink, and the tree of that exact backtrace-rs commit.
LIBRARY = "3772a73c040e367dcae3283688e1782b372b59c8"
BACKTRACE = "d902726a1dcdc1e1c66f73d1162181b5423c645b"
BACKTRACE_TREE = "7f55c64f163ee354275bc92f21496620737401eb"
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def object_id(kind, data):
    # Match Git's existing object IDs, including modes and raw filenames.
    header = f"{kind} {len(data)}\0".encode()
    return hashlib.sha1(header + data).digest()


def tree_id(root, *, library=False):
    entries = []
    if library:
        entries.append((b"backtrace", b"160000 backtrace\0" + bytes.fromhex(BACKTRACE)))
    for path in root.iterdir():
        name = os.fsencode(path.name)
        if path.is_symlink():
            raise SystemExit("Unexpected symlink in Ohm library inputs")
        if path.is_dir():
            mode, key, digest = b"40000", name + b"/", tree_id(path)
        elif path.is_file():
            mode = b"100755" if path.stat().st_mode & 0o100 else b"100644"
            key, digest = name, object_id("blob", path.read_bytes())
        else:
            raise SystemExit("Unexpected file type in Ohm library inputs")
        entries.append((key, mode + b" " + name + b"\0" + digest))
    return object_id("tree", b"".join(entry for _, entry in sorted(entries)))


def fetch_backtrace(dest):
    git = ["git", "-C", dest]
    subprocess.run(["git", "init", "--quiet", dest], check=True)
    subprocess.run([*git, "fetch", "--depth=1", "--no-tags",
                    "https://github.com/rust-lang/backtrace-rs.git", BACKTRACE],
                   check=True, timeout=300)
    commit = subprocess.check_output([*git, "rev-parse", "--verify", "FETCH_HEAD^{commit}"])
    if commit.strip() != BACKTRACE.encode():
        raise SystemExit("Unexpected backtrace commit")
    tree = subprocess.check_output([*git, "rev-parse", "--verify", "FETCH_HEAD^{tree}"])
    if tree.strip() != BACKTRACE_TREE.encode():
        raise SystemExit("Unexpected backtrace commit tree")
    # Keep the working copy byte-identical even on runners with autocrlf.
    subprocess.run([*git, "-c", "core.autocrlf=false", "checkout", "--quiet",
                    "--detach", BACKTRACE], check=True)


def copy_sources(src, tree, backtrace, fetch):
    # Only omit the root gitlink. Nested vendor directories are Rust source.
    shutil.copytree(src, tree, symlinks=True,
                    ignore=lambda path, names: ["backtrace"] if Path(path) == src else [])
    if tree_id(tree, library=True).hex() != LIBRARY:
        raise SystemExit("Unexpected Ohm library tree or Cargo.lock")
    if backtrace is None:
        backtrace = src / "backtrace"
        if not backtrace.exists() or (backtrace.is_dir() and not any(backtrace.iterdir())):
            if not fetch:
                raise SystemExit("Provide --backtrace or use --fetch for the pinned submodule")
            backtrace = tree.parent / "backtrace"
            fetch_backtrace(backtrace)
    dst = tree / "backtrace"
    shutil.copytree(backtrace, dst, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    if tree_id(dst).hex() != BACKTRACE_TREE:
        raise SystemExit("Unexpected Ohm backtrace tree")
    for name in ("backtrace/src/lib.rs", "sysroot/Cargo.toml",
                 "portable-simd/crates/core_simd/src/vendor/x86.rs"):
        if not (tree / name).is_file():
            raise SystemExit(f"Missing Ohm library source: {name}")


def vendor(tree, cargo, fetch):
    lock = (tree / "Cargo.lock").read_bytes()
    packages = tomllib.loads(lock.decode())["package"]
    expected = {}
    for package in packages:
        if "source" not in package:
            continue
        if package["source"] != REGISTRY or not package.get("checksum"):
            raise SystemExit("Expected checksummed crates.io dependencies")
        expected[f"{package['name']}-{package['version']}"] = package["checksum"]
    options = [] if fetch else ["--offline"]
    subprocess.run([cargo, "vendor", "--locked", "--versioned-dirs", *options, "vendor"],
                   cwd=tree, check=True, stdout=subprocess.DEVNULL, timeout=900)
    for name, checksum in expected.items():
        crate = tree / "vendor" / name
        info = json.loads((crate / ".cargo-checksum.json").read_bytes())
        if info.get("package") != checksum or not (crate / "Cargo.toml").is_file():
            raise SystemExit(f"Unexpected vendored crate: {name}")
    # build-sysroot.sh relocates the workspace and symlinks its vendor directory.
    config = tree / ".cargo"
    config.mkdir()
    (config / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "vendored-sources"\n'
        '[source.vendored-sources]\ndirectory = "vendor"\n')
    subprocess.run([cargo, "metadata", "--locked", "--offline", "--format-version=1",
                    "--manifest-path", "sysroot/Cargo.toml"], cwd=tree, check=True,
                   stdout=subprocess.DEVNULL, timeout=180)
    if (tree / "Cargo.lock").read_bytes() != lock:
        raise SystemExit("Ohm library lock changed during staging")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="unpacked pinned Ohm source tree")
    parser.add_argument("output", type=Path, help="new library directory")
    parser.add_argument("--backtrace", type=Path, help="local pinned backtrace-rs source tree")
    parser.add_argument("--fetch", action="store_true", help="allow fetching missing pinned inputs")
    parser.add_argument("--cargo", default="cargo", help="nightly-compatible Cargo executable")
    args = parser.parse_args()
    src = (args.source / "library").resolve(strict=True)
    out = args.output.absolute()
    if out.exists() or out.is_symlink() or out.resolve().is_relative_to(src):
        parser.error("Choose a fresh library directory outside the input tree")
    if args.backtrace and out.resolve().is_relative_to(args.backtrace.resolve()):
        parser.error("Keep the output outside the backtrace checkout")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        tree = Path(tmp) / "library"
        copy_sources(src, tree, args.backtrace, args.fetch)
        # Modify only the private copy after validating the entire upstream tree.
        stage = runpy.run_path(str(Path(__file__).with_name("stage-build-std.py")))
        stage["patch_ohm_outline"](tree / "compiler-builtins/compiler-builtins/src/aarch64_outline_atomics.rs")
        cargo = shutil.which(args.cargo)
        if cargo is None:
            parser.error("Expected a nightly-compatible Cargo executable")
        vendor(tree, str(Path(cargo).absolute()), args.fetch)
        tree.rename(out)


if __name__ == "__main__":
    main()
