"""Verify that reversing training data changes branch layout."""
import re
from native_flags import counter_flags
from pgo import merge
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
env.pop("RUSTLE_PGO_REPORT", None)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    source = root / "probe.rs"
    source.write_text("""
#[inline(never)]
#[unsafe(no_mangle)]
pub fn choose(x: i32) -> i32 {
    if x > 0 { std::hint::black_box(x*3) } else { std::hint::black_box(x+7) }
}
fn main() {
    let x = if std::env::args().len() > 1 { -1 } else { 1 };
    for _ in 0..500 { assert_eq!(choose(std::hint::black_box(x)), if x>0 {3} else {6}); }
}
""")
    exe = root / "probe"
    cmd = [compiler, f"-Zcodegen-backend={backend}", "-Zno-profiler-runtime", "-O",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", source, "-o", exe]
    collector = root / "collector.o"
    subprocess.run(["gcc", "-DRUSTLE_PGO", "-fPIC", "-c",
                    Path(__file__).with_name("native-coverage.c"), "-o", collector], check=True)
    subprocess.run([*cmd, "-Cprofile-generate", *counter_flags(collector)], env=env, check=True)
    training = root / "train"
    exe.rename(training)

    # A bare training flag uses the workload's cwd without a runner.
    env.pop("RUSTLE_PGO_DIR", None)
    default = root / "default"
    default.mkdir()
    subprocess.run([training], cwd=default, env=env, check=True)
    merge(default, root / "default.pgo")
    bad = subprocess.run([training], cwd=default, env=dict(env, RUSTLE_PGO_DIR=""),
                         capture_output=True)
    if bad.returncode != 125 or len(list(default.glob("regions.*"))) != 1:
        raise SystemExit("Empty native training override fell back to the current directory")

    # Even if both collectors are linked, a coverage-only executable
    # must not emit a PGO file or default to writing coverage in cwd.
    coverage = root / "coverage.o"
    subprocess.run(["gcc", "-fPIC", "-c", Path(__file__).with_name("native-coverage.c"),
                    "-o", coverage], check=True)
    subprocess.run([*cmd, "-Cinstrument-coverage", *counter_flags(collector, coverage)], env=env, check=True)
    env.pop("RUSTLE_COVERAGE_DIR", None)
    subprocess.run([exe], cwd=root, env=env, check=True)
    reports = root / "reports"
    reports.mkdir()
    subprocess.run([exe], cwd=root, env=dict(env, RUSTLE_COVERAGE_DIR=str(reports)), check=True)
    if any(root.glob("regions.*")) or len(list(reports.glob("regions.*"))) != 1:
        raise SystemExit("Unexpected coverage-only output destination")

    # The parent, child and grandchild each contribute only their
    # own hits. Check every payload word as well as both counter positions.
    fork_probe = root / "fork-probe"
    # Match rustc's -nodefaultlibs order, with the collectors after libc.
    # Check both the dynamic libc linker script and the static archive.
    for mode in ("-pie", "-static-pie"):
        subprocess.run(["gcc", "-Wall", "-Wextra", "-Werror", "-pthread", "-O2",
                        "-fuse-ld=bfd", "-nodefaultlibs", mode,
                        Path(__file__).with_name("test-counter-fork.c"),
                        "-Wl,--start-group", "-lgcc", "-lgcc_eh", "-lc", "-Wl,--end-group",
                        collector, coverage, "-lc", "-o", fork_probe], check=True)
        cov_dir, pgo_dir = root / ("fork-cov" + mode), root / ("fork-pgo" + mode)
        cov_dir.mkdir()
        pgo_dir.mkdir()
        fork_env = dict(env, RUSTLE_COVERAGE_DIR=str(cov_dir), RUSTLE_PGO_DIR=str(pgo_dir))
        subprocess.run([fork_probe], env=fork_env, check=True, timeout=30)
        for directory, fmt, expected in (
            (cov_dir, "<7Q", [(n, 24, 11, 2 * n, 32, 12, 13) for n in (5, 7, 9)]),
            (pgo_dir, "<6Q", [(n, 21, 22, 2 * n, 23, 24) for n in (5, 7, 9)]),
        ):
            actual = sorted(struct.unpack(fmt, f.read_bytes()) for f in directory.glob("regions.*"))
            if actual != expected:
                raise SystemExit("Forked collector duplicated counts or modified metadata")
        subprocess.run([fork_probe, "threaded"], env=fork_env, check=True, timeout=30)
        if any(len(list(d.glob("regions.*"))) != 4 for d in (cov_dir, pgo_dir)):
            raise SystemExit("Expected only the parent report after a threaded fork")

    # Exercise error paths independently of Rust codegen. Never publish a
    # header-only record that coverage.py would reject on receipt.
    for wrap, expected in ((False, b"counter output failed"),
                           (True, b"counter fork registration failed")):
        probe = b"""
#include <stdint.h>
uint64_t bad[] __attribute__((section("rustle_cov"), aligned(8))) = {1, 16};
int __wrap_pthread_atfork(void (*a)(void), void (*b)(void), void (*c)(void)) {
    return 1;
}
int main(void) { return 0; }
"""
        extra = ["-Wl,--wrap=pthread_atfork"] if wrap else []
        subprocess.run(["gcc", "-pthread", *extra, coverage, "-x", "c", "-", "-o", fork_probe],
                       input=probe, check=True)
        failed = subprocess.run([fork_probe], env=dict(env, RUSTLE_COVERAGE_DIR=str(root)),
                                capture_output=True, timeout=30)
        if failed.returncode != 125 or expected not in failed.stderr:
            raise SystemExit("Unexpected collector error handling")

    def profile_counts(path, *extra):
        build = subprocess.run([*cmd, f"-Cprofile-use={path}", *extra],
                               env=dict(env, RUSTLE_PGO_REPORT="1"), check=True, capture_output=True)
        rows = [line for line in build.stderr.splitlines() if line.startswith(b"rustle-pgo:")]
        pattern = rb"rustle-pgo: local=(\d+) matched=(\d+) cold_blocks=(\d+)"
        counts = [re.fullmatch(pattern, row) for row in rows]
        if not counts or not all(counts):
            raise SystemExit("Missing or malformed native profile report")
        return tuple(sum(int(m[i]) for m in counts) for i in (1, 2, 3))

    for direction, args in (("jle", []), ("jg", ["negative"])):
        folder = root / direction
        folder.mkdir()
        for _ in range(2):
            subprocess.run([training, *args], env=dict(env, RUSTLE_PGO_DIR=str(folder)), check=True)
        profile = folder / "profile"
        merge(folder, profile)
        if direction == "jle":
            local, matched, cold = profile_counts(profile)
            if not (0 < matched <= local and cold > 0):
                raise SystemExit("Expected matching native profile and cold blocks")
        else:
            silent = subprocess.run([*cmd, f"-Cprofile-use={profile}"], env=env,
                                    check=True, capture_output=True)
            if b"rustle-pgo:" in silent.stderr:
                raise SystemExit("Unexpected native profile report")
        for test in ([], ["negative"]):
            subprocess.run([exe, *test], check=True)
        asm = subprocess.check_output(["objdump", "--disassemble=choose", exe], text=True)
        if "lock add" in asm or not re.search(rf"\b{direction}\b", asm):
            raise SystemExit(f"Unexpected branch layout: {asm}")
    # A flat profile still matches even though it has no cold blocks.
    flat = root / "flat.pgo"
    records = struct.iter_unpack("<QQQ", profile.read_bytes()[8:])
    flat.write_bytes(b"RUSTPGO1" + b"".join(struct.pack("<QQQ", key, block, 1)
                                            for key, block, _ in records))
    local, matched, cold = profile_counts(flat)
    if not (0 < matched <= local and cold == 0):
        raise SystemExit("A matching flat profile was reported as stale")
    # Changing the crate name invalidates all local keys. This is a
    # diagnostic only and must not prevent compiling or running.
    local, matched, cold = profile_counts(profile, "--crate-name", "untrained")
    if not local or matched or cold:
        raise SystemExit("Unexpected matches for an untrained crate")
    subprocess.run([exe], check=True)

    profile.write_bytes(b"RUSTPGO1bad")
    bad = subprocess.run([*cmd, f"-Cprofile-use={profile}"], env=env, capture_output=True)
    if bad.returncode == 0 or b"Malformed Rustle profile" not in bad.stderr:
        raise SystemExit("Malformed native profile was not diagnosed")

    # Multiple CGUs request one path relative to the workload's working
    # directory. Native records must still be consumable by the normal merger.
    generate = [*cmd, "-Ccodegen-units=2", *counter_flags(collector)]
    subprocess.run([*generate, "-Cprofile-generate=training files/counts"], env=env, check=True)
    outputs = root / "training files" / "counts"
    subprocess.run([exe], cwd=root, env=env, check=True)
    merge(outputs, root / "compiled.pgo")
    override = root / "override"
    subprocess.run([exe], cwd=root, env=dict(env, RUSTLE_PGO_DIR=str(override)), check=True)
    merge(override, root / "override.pgo")
    if len(list(outputs.glob("regions.*"))) != 1:
        raise SystemExit("Unexpected native training destination")

    # A regular file in place of the output directory must make the
    # workload fail visibly instead of silently discarding the profile.
    blocked = root / "blocked"
    blocked.write_text("keep")
    bad = subprocess.run([exe], cwd=root, env=dict(env, RUSTLE_PGO_DIR=str(blocked)),
                         capture_output=True)
    if (bad.returncode != 125 or bad.stderr != b"Rustle counter output failed\n"
            or blocked.read_text() != "keep"):
        raise SystemExit("Invalid native training destination was not diagnosed")
    bad = subprocess.run([*generate, "-Cprofile-generate="], env=env, capture_output=True)
    if not bad.returncode:
        raise SystemExit("Accepted an empty native training directory")

    # Line offsets are relative to the function identifier.
    source.write_text("""
#[inline(never)]
#[unsafe(no_mangle)]
pub fn choose(x: i32) -> i32 {
    if x > 0 {
        std::hint::black_box(x * 3)
    } else {
        std::hint::black_box(x + 7)
    }
}
fn main() { assert_eq!(choose(1), 3); assert_eq!(choose(-1), 6); }
""")
    samples = root / "flat.prof"
    variants = []
    for yes, no in ((2000, 1), (1, 2000)):
        samples.write_text(f"choose:2001:10\n 2: {yes}\n 4.0: {no}\n")
        run = subprocess.run([*cmd, f"-Cprofile-sample-use={samples}"], check=True,
                             env=dict(env, RUSTLE_PGO_REPORT="1"), capture_output=True)
        if not re.search(rb"matched=[1-9]\d* cold_blocks=[1-9]", run.stderr):
            raise SystemExit(f"Sampled cold block missing: {run.stderr}")
        subprocess.run([exe], check=True, timeout=30)
        obj = subprocess.check_output(["objdump", "-d", "--disassemble=choose", exe])
        variants.append(re.findall(rb"\t([a-z]+)\s", obj))
    if not variants[0] or variants[0] == variants[1]:
        raise SystemExit("Sampled branches did not affect layout")
    # Both inputs were accepted above. JIT must not silently substitute
    # the empty default profile, even on a build without JIT support.
    jit = [compiler, f"-Zcodegen-backend={backend}", "-Zno-profiler-runtime",
           "-Cllvm-args=jit-mode", "--emit=obj", source, "-o", root / "jit.o"]
    for flag in ("-Cprofile-generate", f"-Cprofile-use={flat}", f"-Cprofile-sample-use={samples}"):
        bad = subprocess.run([*jit, flag], env=env, capture_output=True, timeout=30)
        if (not bad.returncode or (root / "jit.o").exists()
                or b"Rustle native profiles require ahead-of-time code generation" not in bad.stderr):
            raise SystemExit("Missing native profile diagnostic in JIT mode")

    # A header-only profile is valid, but cannot supply block layout hints.
    for rows, warn in (("", True), (" 2: 0\n", False)):
        samples.write_text(f"choose:2001:10\n{rows}other:0:0\n")
        run = subprocess.run([*cmd, f"-Cprofile-sample-use={samples}"], env=env,
                             check=True, capture_output=True)
        if (b"Sample profile contains no line records" in run.stderr) != warn:
            raise SystemExit(f"Unexpected sample profile warning: {run.stderr}")
        subprocess.run([exe], check=True, timeout=30)
    samples.write_text("choose:2001:10\n 2.1: 18\n")
    bad = subprocess.run([*cmd, f"-Cprofile-sample-use={samples}"], env=env, capture_output=True)
    if bad.returncode == 0 or b"Invalid sample text profile" not in bad.stderr:
        raise SystemExit("Unsupported sample discriminator was not rejected")

    # A stale caller offset now points at a callee in the same source file.
    # Inlining must not transfer the caller's flat samples into that body.
    program = """
#[inline(never)]
#[unsafe(no_mangle)]
pub fn choose(x: i32) -> i32 {
    if x > 0 {
        helper(x)
    } else {
        std::hint::black_box(x + 7)
    }
}
#[inline(always)]
fn helper(x: i32) -> i32 {
    let value = x * 3;
    std::hint::black_box(value)
}
fn main() { assert_eq!(choose(1), 3); assert_eq!(choose(-1), 6); }
"""
    source.write_text(program)
    lines = program.splitlines()
    first = lines.index("pub fn choose(x: i32) -> i32 {")
    stale = lines.index("    let value = x * 3;") - first
    samples.write_text(f"choose:2002:10\n 4: 2000\n {stale}: 1\n {stale + 1}: 1\n")
    run = subprocess.run([*cmd, "-Zinline-mir=yes", "-Ccodegen-units=1",
                          f"-Cprofile-sample-use={samples}"], check=True,
                         env=dict(env, RUSTLE_PGO_REPORT="1"), capture_output=True)
    if not re.search(rb"matched=1 cold_blocks=0\b", run.stderr):
        raise SystemExit(f"Flat samples leaked into an inlined function: {run.stderr}")
    subprocess.run([exe], check=True, timeout=30)
