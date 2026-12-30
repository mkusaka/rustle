#!/usr/bin/env python3
"""Compare selected rust-src test modules on GNU Linux under QEMU."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
library_tests = runpy.run_path(str(ROOT / "tools/test-rust-library.py"))
MODULES = {
    "coretests": "array atomic ffi hint intrinsics option result mem future task panic pin ptr".split(),
    "alloctests": "arc boxed c_str rc string sync vec task testing".split(),
}
TARGETS = {"riscv64": "riscv64gc-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu"}


def setup(root, library):
    # Restrict module discovery in a scratch copy. Keep the upstream feature
    # gates, shared helpers, manifest and selected module contents intact.
    for name, modules in MODULES.items():
        shutil.copytree(library / name, root / name)
        path = root / name / "tests/lib.rs"
        src = path.read_text()
        pattern = re.compile(r"^mod (\w+);$", re.M)
        missing = set(modules) - set(pattern.findall(src))
        if missing:
            raise RuntimeError(f"missing {name} modules: {sorted(missing)}")
        path.write_text(pattern.sub(lambda m: m[0] if m[1] in modules else "", src))
    (root / ".cargo").mkdir()
    (root / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with = "vendor"\n[source.vendor]\ndirectory = '
        + json.dumps(str(library / "vendor")) + '\n')
    (root / "Cargo.toml").write_text(
        '[workspace]\nmembers = ' + json.dumps(list(MODULES)) + '\nresolver = "3"\n'
        '[profile.dev]\ndebug = 0\nincremental = false\ncodegen-units = 16\n')


def compare(plugin, arch, root):
    target = TARGETS[arch]
    nightly = library_tests["audit"]["NIGHTLY"]
    sysroot = Path(subprocess.check_output(["rustc", nightly, "--print", "sysroot"], text=True).strip())
    setup(root, sysroot / "lib/rustlib/src/rust/library")
    cargo = str(sysroot / "bin/cargo")
    cli = str(ROOT / "crates/cli/target/debug/cargo-rustle")
    env = dict(os.environ, RUSTUP_TOOLCHAIN=nightly.removeprefix("+"), RUSTC_BOOTSTRAP="1",
               RUST_TEST_THREADS="2", OVERRIDE_SEED="20261113", CARGO=cargo,
               CARGO_TARGET_DIR=str(root / "target"), CARGO_INCREMENTAL="0")
    runner = "CARGO_TARGET_" + target.upper().replace("-", "_") + "_RUNNER"
    env.setdefault(runner, f"qemu-{arch} -L /usr/{arch}-linux-gnu")
    subprocess.run([cargo, "generate-lockfile", "--offline"], cwd=root, env=env, check=True, timeout=60)
    control = dict(env, RUSTFLAGS=f"-Zcodegen-backend=llvm -Clinker={arch}-linux-gnu-gcc -Clink-arg=-fuse-ld=bfd")
    rustle = dict(env, RUSTLE_ROOT=str(ROOT), RUSTLE_CLIF_BACKEND=str(plugin), RUSTLE_TRACE="1",
                  RUSTLE_BACKEND=str(ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
    for name in MODULES:
        args = ["test", "--offline", "--locked", "--target", target, "-p", name, "--test", name]
        expected = None
        for cmd, child in (([cargo], control), ([cli, "rustle"], rustle)):
            result = subprocess.run([*cmd, *args], cwd=root, env=child, capture_output=True,
                                    text=True, timeout=900)
            if result.returncode:
                print(result.stdout[-3000:], result.stderr[-3000:])
                result.check_returncode()
            rows = library_tests["outcomes"](result.stdout)
            if expected is None:
                expected = rows
                continue
            if rows != expected:
                raise RuntimeError(f"{target} {name} results differ from LLVM")
            traces = [json.loads(row) for row in re.findall(r'^rustle: (\{.*\})$', result.stderr, re.M)]
            if not traces or any(t["backend"] != "cranelift" or t["llvm_items"] for t in traces):
                raise RuntimeError(f"{target} {name} missing Cranelift-only target traces")
            passed = library_tests["expected_count"](rows, "ok")
            print(f"{target} {name} matches LLVM: {passed} passed, {len(rows) - passed} ignored", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=TARGETS)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        compare(opts.plugin.resolve(strict=True), opts.arch, Path(tmp))
