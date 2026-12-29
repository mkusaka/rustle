#!/usr/bin/env python3
"""Stage rustdoc for the pinned Ohm compiler in its own Cargo workspace."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tomllib


TOOLS = Path(__file__).resolve().parent
CRATES = {
    "rustdoc-tool": "src/tools/rustdoc",
    "rustdoc": "src/librustdoc",
    "rustdoc-json-types": "src/rustdoc-json-types",
}
WORKSPACE = """[workspace]
resolver = "3"
members = ["src/tools/rustdoc"]

[profile.dev]
debug = 0
incremental = false
"""


def validate(upstream, lock):
    # The isolated graph may disable features used elsewhere by Ohm, but
    # must not change registry sources, versions or archive checksums.
    def identity(package):
        return (package["name"], package["version"], package.get("source"),
                package.get("checksum"))

    allowed = {identity(p) for p in tomllib.loads(upstream)["package"]}
    selected = tomllib.loads(lock)
    if selected["version"] != 4:
        raise SystemExit("Unexpected Ohm rustdoc lock version")
    local = set()
    for package in selected["package"]:
        if identity(package) not in allowed:
            raise SystemExit(f"Unpinned Ohm rustdoc dependency: {package['name']}")
        if "source" not in package:
            local.add(package["name"])
    if local != set(CRATES):
        raise SystemExit("Unexpected local crates in Ohm rustdoc lock")


def coverage_offset(text):
    # Ohm injects both an attribute and an extern crate declaration.
    # Match the Rustle host's standalone coverage line mapping.
    anchor = r'''crate_level_code.push_str(&format!("extern crate r#{crate_name};\n"));
            line_offset += 1;'''
    if text.count(anchor) != 1 or "RUSTLE_COVERAGE_DIR" in text:
        raise SystemExit("Unexpected Ohm rustdoc crate injection")
    return text.replace(anchor, anchor + """
            if std::env::var_os("RUSTLE_COVERAGE_DIR").is_some() {
                line_offset += 1;
            }""")


def stage(source, output):
    if output.exists() or output.is_symlink():
        raise SystemExit("Choose a fresh Ohm rustdoc workspace")
    original = (source / "Cargo.lock").read_bytes()
    expected = json.loads((TOOLS / "ohm-inputs.json").read_text())["Cargo.lock"]
    if hashlib.sha256(original).hexdigest() != expected:
        raise SystemExit("Unexpected Ohm source lock")
    lock = (TOOLS / "ohm-rustdoc.lock").read_bytes()
    validate(original.decode(), lock.decode())
    for name, directory in CRATES.items():
        if output.resolve().is_relative_to((source / directory).resolve()):
            raise SystemExit("Keep rustdoc output outside the input crates")
        manifest = tomllib.loads((source / directory / "Cargo.toml").read_text())
        if manifest["package"]["name"] != name:
            raise SystemExit(f"Unexpected Ohm manifest for {name}")
    injection = Path("src/librustdoc/doctest/make.rs")
    patched = coverage_offset((source / injection).read_text())

    # rustc_private crates must come from the staged Ohm sysroot. Keep
    # compiler/ outside this workspace and retain the original relative paths.
    output.mkdir()
    for directory in CRATES.values():
        shutil.copytree(source / directory, output / directory)
    (output / injection).write_text(patched)
    (output / "Cargo.toml").write_text(WORKSPACE)
    (output / "Cargo.lock").write_bytes(lock)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="verified, unpacked Ohm source tree")
    parser.add_argument("output", type=Path, help="new standalone rustdoc workspace")
    args = parser.parse_args()
    stage(args.source, args.output)
