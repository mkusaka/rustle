"""Install the pinned library workspace Cargo probes for -Zbuild-std."""
import json
from pathlib import Path
import shutil
import sys
import tomllib

# Cargo's standard-library workspace excludes dev dependencies and optional
# native compiler-rt builds. Patching them would warn for every invocation.
OPTIONAL = {"cc", "find-msvc-tools", "shlex", "rand", "rand_core", "rand_xorshift"}


def patched_manifest(source):
    manifest = (source / "Cargo.toml").read_text()
    lock = tomllib.loads((source / "Cargo.lock").read_text())
    anchor = "[patch.crates-io]\n"
    if manifest.count(anchor) != 1:
        raise SystemExit("Unexpected Rust library workspace patch table")
    # Cargo loads the application's config for build-std, ignoring rust-src's
    # .cargo/config.toml. Restrict path overrides to the standard library so
    # the application's own dependency sources and lockfile remain untouched.
    patches = []
    for package in lock["package"]:
        name = package["name"]
        if not package.get("source") or name in OPTIONAL:
            continue
        path = f"vendor/{name}-{package['version']}"
        if not (source / path / "Cargo.toml").is_file():
            raise SystemExit("Missing vendored Rust library dependency")
        patches.append(f"{json.dumps(name)} = {{ path = {json.dumps(path)} }}")
    staged = manifest.replace(anchor, anchor + "\n".join(patches) + "\n")
    tomllib.loads(staged)
    return staged


def stage(host, sysroot):
    relative = Path("lib/rustlib/src/rust/library")
    source = host / relative
    output = sysroot / relative
    staged = patched_manifest(source)
    shutil.copytree(source, output)
    (output / "Cargo.toml").write_text(staged)


if __name__ == "__main__":
    stage(*map(Path, sys.argv[1:]))
