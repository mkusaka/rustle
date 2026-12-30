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


OUTLINE = Path("compiler-builtins/compiler-builtins/src/aarch64_outline_atomics.rs")


def patch_ohm_outline(source, *, verify=False):
    # Ohm 1.100 uses a naked assembly implementation with the original
    # expected value saved in x16:x17. Validate mismatches just as we do
    # in the nightly compiler-builtins implementation below.
    text = source.read_text()
    anchor = """                    concat!(stxp!($ordering), " w15, x2, x3, [x4]"),
                    "cbnz   w15, 0b",
                    "1:",
                    "ret","""
    branch = '''"ccmp   x1, x17, #0, eq",
                    "bne    1f",'''
    patched = """                    concat!(stxp!($ordering), " w15, x2, x3, [x4]"),
                    "cbnz   w15, 0b",
                    "ret",
                    "1:",
                    "stxp   w15, x0, x1, [x4]",
                    "cbnz   w15, 0b",
                    "ret","""
    if text.count(branch) != 1 or text.count(patched if verify else anchor) != 1:
        raise SystemExit("Unexpected Ohm AArch64 CAS16 fallback")
    if not verify:
        source.write_text(text.replace(anchor, patched))


def patch_outline(source):
    # An unsuccessful CAS still has to return an atomic snapshot. Before
    # FEAT_LSE2, a pair load by itself need not be single-copy atomic.
    text = source.read_text()
    prefix = " " * 28
    anchor = prefix + ('\n' + prefix).join((
        '"cbnz w15, 1b",', '"2:",', 'inlateout("x0") expected_lo,',
    ))
    if text.count(anchor) != 1 or text.count('"b.ne 2f",') != 1:
        raise SystemExit("Unexpected AArch64 CAS16 fallback")
    replacement = prefix + ('\n' + prefix).join((
        '"cbnz w15, 1b",', '"b 3f",', '"2:",',
        '// Validate both halves on mismatch before returning the old value.',
        '"stxp w15, x0, x1, [x4]",', '"cbnz w15, 1b",', '"3:",',
        'inlateout("x0") expected_lo,',
    ))
    source.write_text(text.replace(anchor, replacement))


def patch_unit(source):
    text = source.read_text()
    marker = "is_bytewise_comparable!(bool, char, super::Ordering, crate::ascii::Char);"
    if text.count(marker) != 1 or "is_bytewise_comparable!(());" in text:
        raise SystemExit("Unexpected core BytewiseEq definitions")
    source.write_text(text.replace(marker, marker + """

// SAFETY: Unit has one value, identical layout on both sides, zero bytes,
// no padding and no provenance. Its equality is exactly bytewise equality.
// Other zero-sized types may have observable PartialEq implementations.
is_bytewise_comparable!(());"""))


def stage(host, sysroot):
    relative = Path("lib/rustlib/src/rust/library")
    source = host / relative
    output = sysroot / relative
    staged = patched_manifest(source)
    shutil.copytree(source, output)
    patch_outline(output / OUTLINE)
    patch_unit(output / "core/src/cmp/bytewise.rs")
    (output / "Cargo.toml").write_text(staged)


if __name__ == "__main__":
    stage(*map(Path, sys.argv[1:]))
