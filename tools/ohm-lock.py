#!/usr/bin/env python3
"""Generate an isolated compiler workspace lock from both pinned Ohm locks."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import tomllib


probe = runpy.run_path(str(Path(__file__).with_name("check-ohm-source.py")))
require, read = probe["require"], probe["read"]
CLIF = "rustc_codegen_cranelift"
ROOTS = ("rustc-main", CLIF)
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def ident(package):
    return package["name"], package["version"], package.get("source", "")


def edges(lock, root):
    # A dependency name is only unambiguous within its original lockfile.
    items = tomllib.loads(lock)["package"]
    packages = {ident(pkg): pkg for pkg in items}
    by_name = defaultdict(list)
    for key in packages:
        by_name[key[0]].append(key)
    seen = set()
    pending = [(root, "0.0.0" if root == "rustc-main" else "0.1.0", "")]
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        deps = set()
        for dep in packages[key].get("dependencies", []):
            name, *parts = dep.split()
            matches = [k for k in by_name[name] if (not parts or k[1] == parts[0])
                       and (len(parts) < 2 or f"({k[2]})" == parts[1])]
            require(len(matches) == 1, "Ambiguous dependency in upstream lock")
            deps.add(matches[0])
        pending.extend(deps)
        yield key, packages[key].get("checksum"), deps


def family(key):
    name, version, source = key
    numbers = version.split(".")
    if source == REGISTRY and re.fullmatch(r"\d+\.\d+\.\d+", version):
        if numbers[0] != "0":
            return name, numbers[0], source
        if numbers[1] != "0":
            return name, ".".join(numbers[:2]), source
    return key


def merge(compiler, backend, imports):
    # This is a resolver seed. Only Cargo can validate semver requirements
    # and remove features activated by unrelated tools in Ohm's workspace.
    checksums = {}
    graph = defaultdict(set)
    selected = {}
    for lock, root in zip((compiler, backend), ROOTS):
        for key, checksum, deps in edges(lock, root):
            require(not key[2] or (key[2] == REGISTRY and re.fullmatch("[0-9a-f]{64}", checksum or "")),
                    "Unpinned dependency in Ohm lock")
            require(checksums.setdefault(key, checksum) == checksum, "Upstream checksums disagree")
            group = family(key)
            if group not in selected or (group != key and
                    tuple(map(int, key[1].split("."))) > tuple(map(int, selected[group][1].split(".")))):
                selected[group] = key
            graph[group].update(map(family, deps))
    for name in imports:
        keys = [k for k in selected if k[0] == name and not k[2]]
        require(len(keys) == 1, "Missing compiler import in upstream lock")
        graph[(CLIF, "0.1.0", "")].add(keys[0])
    counts = Counter(k[0] for k in selected.values())

    def label(key):
        name, version, _ = selected[key]
        return name if counts[name] == 1 else f"{name} {version}"

    lines = ["# Resolver seed for Ohm compiler metadata. Not a validated Cargo.lock.", "version = 4"]
    for key in sorted(selected.values()):
        name, version, source = key
        lines.extend(["", "[[package]]", f'name = "{name}"', f'version = "{version}"'])
        if source:
            lines.extend([f'source = "{source}"', f'checksum = "{checksums[key]}"'])
        dependencies = graph[family(key)]
        if dependencies:
            lines.append("dependencies = [")
            lines.extend(f' "{dep}",' for dep in sorted(map(label, dependencies)))
            lines.append("]")
    return "\n".join(lines) + "\n", checksums


def workspace(source, root, wired, packages):
    (root / "Cargo.toml").write_text(
        '[workspace]\nresolver="3"\nmembers=["compiler/rustc", "compiler/rustc_codegen_cranelift"]\n')
    # Metadata only. Build scripts and actual crate bodies are unnecessary.
    for name, _, registry in packages:
        if registry:
            continue
        directory = "compiler/" + ("rustc" if name == "rustc-main" else name)
        path = root / directory
        manifest = wired if name == CLIF else read(source, directory + "/Cargo.toml")
        data = tomllib.loads(manifest)
        require(data["package"]["name"] == name, "Unexpected compiler manifest")
        (path / "src").mkdir(parents=True)
        (path / "Cargo.toml").write_text(manifest)
        (path / "build.rs").touch()
        default = "src/main.rs" if name == "rustc-main" else "src/lib.rs"
        for target in [data.get("lib", {}), *data.get("test", [])]:
            file = (path / target.get("path", default)).resolve()
            require(file.is_relative_to(root), "Invalid compiler target path")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()


def active(metadata):
    # Cargo records optional LLVM crates in the lock and may list them as
    # workspace members. Only traverse edges selected by the two build roots.
    names = {p["id"]: p["name"] for p in metadata["packages"]}
    require(set(ROOTS) <= set(names.values()), "Cargo did not resolve both compiler roots")
    graph = {n["id"]: n["dependencies"] for n in metadata["resolve"]["nodes"]}
    pending = [k for k, name in names.items() if name in ROOTS]
    visited = set()
    while pending:
        key = pending.pop()
        if key in visited:
            continue
        visited.add(key)
        require(names[key] not in ("rustc_codegen_llvm", "rustc_llvm", "llvm-sys"),
                "Cargo enabled an LLVM dependency for a compiler root")
        pending.extend(graph[key])


def validate(seed, text):
    selected = {ident(pkg): pkg.get("checksum") for pkg in tomllib.loads(seed)["package"]}
    result = tomllib.loads(text)
    require(result["version"] == 4, "Unexpected lock version")
    for package in result["package"]:
        key = ident(package)
        require(key in selected and selected[key] == package.get("checksum"),
                "Cargo selected a dependency outside the pinned resolver seed")
    reachable = {k for root in ROOTS for k, _, _ in edges(text, root)}
    require(len(reachable) == len(result["package"]), "Non-compiler packages in Cargo result")


def configure_vendor(root, vendor):
    path = vendor.resolve(strict=True)
    require(path.is_dir(), "Expected a Cargo vendor directory")
    config = root / ".cargo"
    config.mkdir()
    (config / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "ohm-vendor"\n'
        '[source.ohm-vendor]\ndirectory = ' + json.dumps(str(path), ensure_ascii=False) + '\n')


def cache_miss(error):
    return any(marker in error for marker in (
        b"no matching package named", b"failed to download", b"attempting to make an HTTP request",
        b"failed to select a version for the requirement", b"no matching version"))


def normalize(root, seed, cargo, *, fetch=False, vendor=None):
    lock = root / "Cargo.lock"
    lock.write_text(seed)
    if vendor is not None:
        configure_vendor(root, vendor)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("RUSTLE_", "RUSTFLAGS", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_",
         "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_"))}
    env["CARGO_TERM_COLOR"] = "never"
    for extra in ([], ["--locked"]):
        args = [cargo, "metadata", "--offline", "--format-version=1", *extra,
                "--filter-platform", probe["TRIPLE"], "--features", f"{CLIF}/unwinding,{CLIF}/inline_asm_sym"]
        result = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=180)
        if result.returncode and not extra and fetch and vendor is None and cache_miss(result.stderr):
            # Cargo can update a lock during resolution before discovering
            # an absent crate archive. Verify the graph before any download.
            validate(seed, lock.read_text())
            downloaded = subprocess.run(
                [cargo, "fetch", "--locked", "--target", probe["TRIPLE"]],
                cwd=root, env=env, capture_output=True, timeout=600)
            require(downloaded.returncode == 0, "Locked Cargo fetch failed. Check the registry index and lock.")
            result = subprocess.run(args, cwd=root, env=env, capture_output=True, timeout=180)
        require(result.returncode == 0, "Cargo metadata failed. Check the offline cache, vendor and compiler.")
        active(json.loads(result.stdout))
    text = lock.read_text()
    validate(seed, text)
    # Cargo retains leading comments when rewriting the resolver seed.
    body = text.splitlines(keepends=True)
    while body and body[0].startswith("#"):
        body.pop(0)
    return ("# This file is automatically @generated by Cargo.\n"
            "# It is not intended for manual editing.\n" + "".join(body))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new lock file, never overwritten")
    parser.add_argument("--cargo", default="cargo", help="Cargo executable name or absolute path")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--seed-only", action="store_true", help="write an unvalidated resolver seed")
    mode.add_argument("--fetch", action="store_true", help="allow cargo fetch --locked on cache miss")
    mode.add_argument("--vendor", type=Path, help="resolve offline from an existing Cargo vendor directory")
    args = parser.parse_args()
    require(not args.output.exists(), "Choose a fresh output file")
    manifest = read(args.source, f"compiler/{CLIF}/Cargo.toml")
    imports, wired = probe["wire"](args.source, manifest)
    seed, packages = merge(read(args.source, "Cargo.lock"),
                           read(args.source, f"compiler/{CLIF}/Cargo.lock"), imports)
    validate(seed, seed)
    if args.seed_only:
        text, kind = seed, "Unvalidated resolver seed"
    else:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            workspace(args.source, root, wired, packages)
            if args.fetch:
                # A cold sparse index cannot prune the initial union before
                # fetch --locked. Start with the already normalized closure.
                pinned = Path(__file__).with_name("ohm-host.lock").read_text()
                validate(seed, pinned)
                seed = pinned
            text = normalize(root, seed, args.cargo, fetch=args.fetch, vendor=args.vendor)
            kind = "Cargo-validated lock"
    require(probe["version"](text) == "0.135.0", "Expected Cranelift 0.135.0")
    with args.output.open("xb") as output:
        output.write(text.encode())
    print(f"{kind} SHA-256 {hashlib.sha256(text.encode()).hexdigest()}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, KeyError):
        sys.exit("Ohm lock generation failed. Check Git, Cargo, source objects and a fresh output path.")
