"""Exercise Cargo's std layout without rebuilding the entire standard library."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


stage = runpy.run_path(str(Path(__file__).with_name("stage-sysroot.py")))["stage"]
target = sys.argv[1]
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    (root / "src").mkdir()
    (root / "std/src").mkdir(parents=True)
    (root / "Cargo.toml").write_text("""
[package]
name = "sysroot"
version = "0.0.0"
edition = "2024"
[workspace]
members = ["std"]
[dependencies]
probe = { package = "std", path = "std" }
""")
    (root / "src/lib.rs").write_text("pub use probe::answer;")
    (root / "std/Cargo.toml").write_text("""
[package]
name = "std"
version = "0.0.0"
edition = "2024"
[lib]
crate-type = ["dylib", "rlib"]
""")
    (root / "std/src/lib.rs").write_text("#[inline(never)] pub fn answer() -> u32 { std::hint::black_box(42) }")
    build = root / "build"
    env = dict(os.environ, CARGO_TARGET_DIR=str(build), CARGO_BUILD_BUILD_DIR=str(build),
               __CARGO_DEFAULT_LIB_METADATA="rustle-clif")
    result = subprocess.check_output(
        ["cargo", "build", "--quiet", "--offline", "--release", "--target", target,
         "-Zembed-metadata=no", "--message-format=json-render-diagnostics"],
        cwd=root, env=env, text=True, timeout=180)
    items = list(map(json.loads, result.splitlines()))
    std, = [i for i in items if i["reason"] == "compiler-artifact" and i["target"]["name"] == "std"]
    files = list(map(Path, std["filenames"]))
    archive, = [f for f in files if f.suffix == ".rlib"]
    metadata = archive.with_suffix(".rmeta")
    hashed = archive.with_suffix(".so")
    plain = build / target / "release/libstd.so"
    if plain.read_bytes() != hashed.read_bytes():
        raise SystemExit("Unexpected Cargo dylib layout")
    for layout, dylib in (("plain", plain), ("hashed", hashed)):
        lib = root / layout
        fixture = dict(std, filenames=[dylib, archive, metadata])
        installed = stage([fixture], build / target, lib, "host")
        if installed != {"std"} or set(lib.iterdir()) != {lib / f.name for f in (archive, metadata, hashed)}:
            raise SystemExit("Expected hashed host std artifacts")

    static = root / "static"
    installed = stage(items, build / target, static, "target")
    if installed != {"std"} or set(static.iterdir()) != {static / archive.name, static / metadata.name}:
        raise SystemExit("Expected only the original archive and metadata for the target")
    for original in (archive, metadata):
        if original.read_bytes() != (static / original.name).read_bytes():
            raise SystemExit("Unexpected target artifact contents")

    checks = runpy.run_path(str(Path(__file__).with_name("verify-sysroot.py")))
    metadata_set, verify_shared = checks["metadata_set"], checks["verify_shared"]
    verify_shared(static, "target")
    verify_shared(root / "plain", "host")
    verify_shared(root / "hashed", "host")
    # A second library with the expected filename but a different SONAME
    # must not be accepted by a metadata-only check.
    wrong = root / "wrong"
    wrong.mkdir()
    for f in (root / "plain").iterdir():
        (wrong / ("libstd-dead" + f.suffix)).hardlink_to(f)
    for lib, mode in ((static, "host"), (root / "plain", "target"), (wrong, "host")):
        try:
            verify_shared(lib, mode)
        except SystemExit as err:
            if lib == wrong and "SONAME" not in str(err):
                raise
        else:
            raise SystemExit("Accepted an unexpected staged shared library")

    if metadata_set(static, installed) != {static / metadata.name}:
        raise SystemExit("Unexpected target metadata set")
    (static / metadata.name).unlink()
    try:
        metadata_set(static, installed)
    except SystemExit as err:
        if "Missing staged metadata for std" not in str(err):
            raise
    else:
        raise SystemExit("Missing libstd metadata was not detected")

    other = metadata.with_name("libstd-dead.rmeta")
    other.write_bytes(b"unrelated metadata")
    mismatched = [
        dict(std, filenames=[plain, archive]),
        dict(std, filenames=[plain, archive, other]),
        dict(std, filenames=[plain, archive, metadata, other]),
        dict(std, filenames=[hashed.with_name("libstd-dead.so"), archive, metadata]),
        dict(std, target={"name": "unrelated"}, filenames=[other]),
    ]
    for index, bad in enumerate(mismatched):
        try:
            stage([bad], build / target, root / f"bad{index}", "host")
        except SystemExit as err:
            if "std" not in str(err):
                raise
        else:
            raise SystemExit("Accepted mismatched host std files")

    # Alias the tiny stand-in so the libtest harness still uses the seed's std.
    lib = root / "plain"
    (root / "check.rs").write_text("extern crate probe; #[test] fn loaded() { assert_eq!(probe::answer(), 42); }")
    subprocess.run([env["RUSTC_WRAPPER"], env["RUSTC"], "--test", "-Cprefer-dynamic",
                    "--extern", f"probe={lib / metadata.name}", "--extern", f"probe={lib / hashed.name}",
                    "check.rs", "-o", "check"], cwd=root, env=env, check=True, timeout=120)
    env["LD_LIBRARY_PATH"] = str(lib) + os.pathsep + env["LD_LIBRARY_PATH"]
    deps = subprocess.check_output(["ldd", "./check"], cwd=root, env=env, text=True, timeout=30)
    if f"=> {lib / hashed.name} " not in deps:
        raise SystemExit("Test harness did not load the staged dylib")
    subprocess.run(["./check"], cwd=root, env=env, check=True, timeout=60)
