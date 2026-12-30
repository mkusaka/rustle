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
audit_trace = runpy.run_path(str(ROOT / "tools/audit-cross-trace.py"))["audit"]
MODULES = {
    "coretests": "array atomic ffi hint intrinsics option result mem future task panic pin ptr".split(),
    "alloctests": "arc boxed c_str rc string sync vec task testing".split(),
}
TARGETS = {"s390x": "s390x-unknown-linux-gnu", "riscv64": "riscv64gc-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu"}


# rust-src explicitly warns that these compare usize::MAX unit elements
# without optimization. Unlike the staged host sysroot, prebuilt targets
# do not have Rustle's dedicated BytewiseEq implementation for ().
MAX_UNIT_CASES = [
    f"slice::{method}_{case}"
    for method in ("split_off", "split_off_mut")
    for case in ("in_bounds_max_range_to", "oob_max_range_to_inclusive", "in_bounds_max_range_from")
]


def setup(root, library, extended):
    # Restrict module discovery in a scratch copy. Keep the upstream feature
    # gates, shared helpers, manifest and selected module contents intact.
    for name, modules in MODULES.items():
        shutil.copytree(library / name, root / name)
        if extended:
            continue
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


def filters(name, extended, stress, build_std):
    if not extended:
        return [], 0
    if name == "alloctests":
        # Includes 1,100,000-element inputs across both sorting algorithms.
        return ([], 0) if stress else (["--skip", "sort::"], 438)
    excluded = [] if build_std else MAX_UNIT_CASES.copy()
    if not stress:
        # This one test performs over a billion element comparisons under
        # emulation. Preserve the similarly named panic and bounds tests.
        excluded.append("slice::select_nth_unstable")
    args = ["--exact"] if excluded else []
    for case in excluded:
        args.extend(["--skip", case])
    return args, len(excluded)


def batches(root, split):
    if not split:
        yield
        return
    # Only the scratch harness changes. Limit peak memory while preserving
    # all top-level modules once, including the original nested test names.
    path = root / "coretests/tests/lib.rs"
    src = path.read_text()
    pattern = re.compile(r"^mod (\w+);$", re.M)
    modules = set(pattern.findall(src))
    groups = [{"num"}, {"iter"}, {"slice"}]
    rest = sorted(modules - set.union(*groups))
    groups.extend((set(rest[::2]), set(rest[1::2])))
    if not all(groups) or set.union(*groups) != modules:
        raise RuntimeError("unexpected coretests module layout")
    try:
        for group in groups:
            path.write_text(pattern.sub(lambda m: m[0] if m[1] in group else "", src))
            yield
    finally:
        path.write_text(src)


# The pinned split places all optional exclusions in the slice group.
CORE_COUNTS = (1745, 295, 226, 360, 419)


def group_counts(groups, skipped):
    return (sum(CORE_COUNTS[i - 1] for i in groups), skipped if 3 in groups else 0)


def compare(plugin, arch, root, extended, stress, build_std, suites, split_core=False, core_groups=None):
    target = TARGETS[arch]
    nightly = library_tests["audit"]["NIGHTLY"]
    sysroot = Path(subprocess.check_output(["rustc", nightly, "--print", "sysroot"], text=True).strip())
    setup(root, sysroot / "lib/rustlib/src/rust/library", extended)
    cargo = str(sysroot / "bin/cargo")
    cli = str(ROOT / "crates/cli/target/debug/cargo-rustle")
    env = dict(os.environ, RUSTUP_TOOLCHAIN=nightly.removeprefix("+"), RUSTC_BOOTSTRAP="1",
               RUST_TEST_THREADS="2", OVERRIDE_SEED="20261113", CARGO=cargo,
               CARGO_TARGET_DIR=str(root / "target"), CARGO_INCREMENTAL="0")
    runner = "CARGO_TARGET_" + target.upper().replace("-", "_") + "_RUNNER"
    env.setdefault(runner, f"qemu-{arch} -L /usr/{arch}-linux-gnu")
    subprocess.run([cargo, "generate-lockfile", "--offline"], cwd=root, env=env, check=True, timeout=60)
    if build_std:
        # The pinned nightly uses this test override to locate its library
        # workspace. Verify the selected path before running any maximal cases.
        stage = runpy.run_path(str(ROOT / "tools/stage-build-std.py"))["stage"]
        stage(sysroot, root / "sysroot")
        library = root / "sysroot/lib/rustlib/src/rust/library"
        env["__CARGO_TESTS_ONLY_SRC_ROOT"] = str(library)
    control = dict(env, RUSTFLAGS=f"-Zcodegen-backend=llvm -Clinker={arch}-linux-gnu-gcc -Clink-arg=-fuse-ld=bfd")
    rustle = dict(env, RUSTLE_ROOT=str(ROOT), RUSTLE_CLIF_BACKEND=str(plugin), RUSTLE_TRACE="1",
                  RUSTLE_BACKEND=str(ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
    for name in suites:
        # The baseline AArch64 LLVM control widens f16::mul_add to f32
        # at O0 and double-rounds a pinned coretests input. Use hardware
        # half arithmetic for both runs and audit the baseline separately.
        candidate = rustle
        reference = control
        if extended and arch == "aarch64" and name == "coretests":
            feature = "-Ctarget-feature=+fp16"
            candidate = dict(rustle, QEMU_CPU="max", RUSTFLAGS=feature)
            reference = dict(control, QEMU_CPU="max", RUSTFLAGS=control["RUSTFLAGS"] + " " + feature)
            print(f"{target} {name} uses +fp16 and QEMU max for both backends", flush=True)
        args = ["test", "--offline", "--locked", "--target", target, "-p", name, "--test", name]
        if build_std:
            args.append("-Zbuild-std")
            graph = subprocess.check_output([cargo, *args, "-Zunstable-options", "--unit-graph"],
                                            cwd=root, env=env, text=True, timeout=120)
            core = library / "core/src/lib.rs"
            if not any(Path(unit["target"]["src_path"]) == core for unit in json.loads(graph)["units"]):
                raise RuntimeError("Cargo did not select the staged core library")
        selection, skipped = filters(name, extended, stress, build_std)
        groups = core_groups if name == "coretests" else None
        if groups:
            count, skipped = group_counts(groups, skipped)
        else:
            count = {"coretests": 3045, "alloctests": 1502}[name]
        if selection:
            args.extend(["--", *selection])
        combined = []
        filtered = 0
        for index, _ in enumerate(batches(root, split_core and name == "coretests"), 1):
            if groups and index not in groups:
                continue
            expected = None
            for cmd, child in (([cargo], reference), ([cli, "rustle"], candidate)):
                result = subprocess.run([*cmd, *args], cwd=root, env=child, capture_output=True,
                                        text=True, timeout=None if stress else (7200 if extended else 900))
                if result.returncode:
                    print(result.stdout[-3000:], result.stderr[-3000:])
                    result.check_returncode()
                rows = library_tests["outcomes"](result.stdout)
                total, = re.findall(r"^test result: ok\..*? (\d+) filtered out", result.stdout, re.M)
                if expected is None:
                    expected = (rows, total)
                    continue
                if (rows, total) != expected:
                    raise RuntimeError(f"{target} {name} results differ from LLVM")
                audit_trace(result.stderr.splitlines())
                combined.extend(rows)
                filtered += int(total)
                if split_core and name == "coretests":
                    print(f"{target} {name} group {index}: {len(rows)} outcomes match LLVM", flush=True)
        if filtered != skipped:
            raise RuntimeError(f"unexpected filtered count for {name}: {filtered}")
        if extended:
            if len(combined) + skipped != count or len(set(test for test, _ in combined)) != len(combined):
                raise RuntimeError(f"unexpected or duplicate entries for {name}: {len(combined)} + {skipped}")
        if extended and name == "coretests" and build_std and (not groups or 3 in groups):
            if not all((case, "ok") in combined for case in MAX_UNIT_CASES):
                raise RuntimeError("missing maximal unit-slice cases")
        passed = library_tests["expected_count"](combined, "ok")
        label = name if not groups else f"{name} groups {sorted(groups)}"
        print(f"{target} {label} matches LLVM: {passed} passed, {len(combined) - passed} ignored, {skipped} filtered",
              flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=TARGETS)
    parser.add_argument("--extended", action="store_true",
                        help="keep all upstream modules except slow stress cases and maximal unit slices")
    parser.add_argument("--stress", action="store_true",
                        help="include sort and select_nth_unstable stress cases (implies --extended)")
    parser.add_argument("--build-std", action="store_true",
                        help="rebuild the staged standard library and include maximal unit slices (implies --extended)")
    parser.add_argument("--split-core", action="store_true",
                        help="compile core modules in five serial groups to reduce memory use (implies --extended)")
    parser.add_argument("--suite", action="append", choices=MODULES)
    parser.add_argument("--core-group", type=int, choices=range(1, 6), action="append",
                        help="run only these numbered core groups (repeatable, implies --split-core)")
    opts = parser.parse_args()
    if opts.core_group:
        if opts.suite and "coretests" not in opts.suite:
            parser.error("--core-group requires coretests")
        opts.split_core = True
        opts.suite = opts.suite or ["coretests"]
    with tempfile.TemporaryDirectory() as tmp:
        compare(opts.plugin.resolve(strict=True), opts.arch, Path(tmp),
                opts.extended or opts.stress or opts.build_std or opts.split_core,
                opts.stress, opts.build_std, opts.suite or MODULES, opts.split_core, set(opts.core_group or []))
