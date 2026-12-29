#!/usr/bin/env python3
"""Stage the Cargo gitlink of the pinned Ohm compiler, without building it."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

TOOLS = Path(__file__).resolve().parent
URL = "https://github.com/astral-experiments/ohm-cargo.git"
REVISION = "3abfb697692377d6b9228c1581127155f88e2ff2"
TREE = "a0dc2ed96093807d5a01e489c5495a999f3a3c60"
LOCK = "66ca45dcd1616d346d3afb196d35d222e00737e3"
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def git(directory, *args):
    # Do not inherit a caller's worktree, alternate object stores or URL rewrites.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    result = subprocess.run(["git", "--no-replace-objects", "-C", directory, *args],
                            env=env, capture_output=True, timeout=300)
    require(result.returncode == 0, "Git could not stage the pinned Ohm Cargo source")
    return result.stdout.decode().strip()


def check_inputs(root):
    manifest = tomllib.loads((root / "Cargo.toml").read_text())
    cargo = manifest["package"]
    require((cargo["name"], cargo["version"], cargo["rust-version"]) == ("cargo", "0.101.0", "1.98"),
            "Unexpected Ohm Cargo package")
    features = manifest["features"]
    require(features["default"] == ["http-transport-curl"] and
            set(features["ohm-defaults"]) == {"dep:mimalloc", "dep:object", "dep:toml-spanner"},
            "Unexpected Ohm Cargo feature set")
    lock = tomllib.loads((root / "Cargo.lock").read_text())
    require(lock["version"] == 4 and
            [p["version"] for p in lock["package"] if p["name"] == "cargo"] == ["0.101.0"],
            "Unexpected Ohm Cargo lock")
    for package in lock["package"]:
        if "source" in package:
            require(package["source"] == REGISTRY and re.fullmatch("[0-9a-f]{64}", package.get("checksum", "")),
                    "Expected locked crates.io dependencies")


def stage(destination, repository=None, rust_repository=None):
    destination = destination.absolute()
    require(not destination.exists() and not destination.is_symlink(), "Expected a new output directory")
    if rust_repository is not None:
        import runpy
        rust_revision = runpy.run_path(str(TOOLS / "check-ohm-source.py"))["REVISION"]
        entry = git(rust_repository, "ls-tree", rust_revision, "--", "src/tools/cargo")
        require(entry == f"160000 commit {REVISION}\tsrc/tools/cargo", "Ohm Cargo gitlink mismatch")
    source = URL if repository is None else repository.resolve(strict=True).as_uri()
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        repo, files = Path(tmp) / "git", Path(tmp) / "source"
        # A fresh private index excludes local edits, hooks and untracked files.
        git(tmp, "init", "--bare", "--template=", str(repo))
        git(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--depth=1",
            "--no-recurse-submodules", source, REVISION)
        require(git(repo, "rev-parse", REVISION + "^{tree}") == TREE, "Ohm Cargo tree mismatch")
        files.mkdir()
        git(repo, "read-tree", TREE)
        git(repo, "--work-tree=" + str(files), "checkout-index", "--all")
        require(git(repo, "hash-object", "--no-filters", str(files / "Cargo.lock")) == LOCK,
                "Ohm Cargo lock blob mismatch")
        check_inputs(files)
        # build.rs uses this format for official Rust source archives.
        date = git(repo, "show", "-s", "--format=%cs", REVISION)
        require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", date), "Missing Ohm Cargo commit date")
        (files / "git-commit-info").write_text(f"{REVISION}\n{REVISION[:9]}\n{date}\n")
        files.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--repository", type=Path, help="use a local Ohm Cargo git repository offline")
    parser.add_argument("--rust-repository", type=Path, help="also verify the pinned Ohm Rust gitlink")
    args = parser.parse_args()
    try:
        stage(args.destination, args.repository, args.rust_repository)
    except (OSError, subprocess.TimeoutExpired, KeyError, ValueError):
        raise SystemExit("Could not stage or verify pinned Ohm Cargo inputs") from None
    print(f"Staged Ohm Cargo {REVISION} with verified tree and lock")
