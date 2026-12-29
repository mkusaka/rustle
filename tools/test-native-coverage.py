"""Run a multithreaded coverage probe with the selected compiler and GNU ld."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from native_flags import counter_flags

tools = Path(__file__).resolve().parent
compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
report = runpy.run_path(str(tools / "coverage.py"))
source = """#[inline(never)]
fn choose(x: i32) -> i32 {
    if x > 0 {
        x * 3
    } else {
        x + 7
    }
}
fn main() {
    let threads: Vec<_> = (0..4).map(|_| std::thread::spawn(|| {
        for x in 1..=5000 {
            assert_eq!(choose(std::hint::black_box(x)), x * 3);
        }
    })).collect();
    for t in threads { t.join().unwrap(); }
}
"""
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "probe.rs").write_text(source)
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", RUSTLE_COVERAGE_DIR=tmp)

    def run(*cmd, cwd=root):
        subprocess.run(cmd, cwd=cwd, env=env, check=True, timeout=120)

    run("gcc", "-Wall", "-Wextra", "-Werror", "-fPIC", "-c",
        tools / "native-coverage.c", "-o", "collector.o")
    for opt in (0, 3):
        # The default remaps all scopes. Explicit coverage-only remapping
        # must work even when debug information keeps the original paths.
        scope = ["--remap-path-scope=coverage"] if opt else []
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
            "-Zno-profiler-runtime", "-Clinker=gcc", "-Clinker-features=-lld",
            "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"), "-Ccodegen-units=2",
            f"-Copt-level={opt}", "--remap-path-prefix=" + tmp + "=/project", *scope, "probe.rs")
        for i in (1, 2):
            run("./probe")
            lines = list(report["lcov"](root))
            if any(line.startswith("BR") for line in lines):
                raise SystemExit("Unexpected branches at default coverage level")
            if not {
                "SF:/project/probe.rs", f"DA:4,{20000*i}", "DA:6,0",
                "FN:2,probe::choose", f"FNDA:{20000*i},probe::choose",
                f"FNDA:{i},probe::main", "FNF:4", "FNH:4",
            } <= set(lines):
                raise SystemExit(f"Unexpected Rustle coverage totals at O{opt}, run {i}")
        # The recorded prefix is not a real checkout. Resolve source files
        # only after translating it to the local root.
        relative = set(report["lcov"](root, root, "/project"))
        if not {"SF:probe.rs", "DA:4,40000", "FNDA:40000,probe::choose"} <= relative:
            raise SystemExit("Incorrect source filtering after path remapping")
        for path in root.glob("regions.*"):
            path.unlink()

    # A generic-only library has no generated functions. Its coverage
    # CGU still needs zero-hit source regions, with UTF-8 byte columns.
    empty = """pub fn uncalled<T>() -> &'static str {
    "残り"
}
"""
    (root / "generic.rs").write_text(empty)
    run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
        "-Zno-profiler-runtime", "--crate-type=lib", "--emit=obj", "-Ccodegen-units=1",
        "--remap-path-prefix=" + tmp + "=/project", "generic.rs")
    run("objcopy", "--dump-section=rustle_cov=unused", "generic.o", "copy.o")
    unused = list(report["read_regions"]((root / "unused").read_bytes()))
    if (("/project/generic.rs", 2, 4, 2, 12), 0) not in unused or any(n for _, n in unused):
        raise SystemExit("Missing zero-count UTF-8 region in unused generic")

    (root / "regions.generic").write_bytes((root / "unused").read_bytes())
    if not {"FN:1,generic::uncalled", "FNDA:0,generic::uncalled", "FNF:1", "FNH:0"} <= set(report["lcov"](root)):
        raise SystemExit("Missing uncalled generic function")
    (root / "regions.generic").unlink()

    # Debug-info remapping alone must not change the coverage path. Keep
    # the original name private, including when the assertion fails.
    run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
        "-Zno-profiler-runtime", "--crate-type=lib", "--emit=obj", "-Ccodegen-units=1",
        "--remap-path-prefix=" + tmp + "=/project", "--remap-path-scope=debuginfo", "generic.rs")
    run("objcopy", "--dump-section=rustle_cov=original", "generic.o", "copy.o")
    original = list(report["read_regions"]((root / "original").read_bytes()))
    if not original or {region[0] for region, _ in original} != {str(root / "generic.rs")}:
        raise SystemExit("Debug remapping unexpectedly affected coverage paths")

    # Exercise live code, branch spans and an unused generic function.
    (root / "discard.rs").write_text(empty + source)
    run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
        "-Zno-profiler-runtime", "-Zcoverage-options=branch,discard-all-spans-in-codegen",
        "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
        *counter_flags("collector.o"), "discard.rs")
    run("./discard")
    if any(root.glob("regions.*")):
        raise SystemExit("Discarded coverage spans produced native records")

    inline = """#[inline(always)]
fn adjust(n: u32) -> u32 {
    if n % 2 == 0 {
        n / 2
    } else {
        n + 1
    }
}
fn main() {
    assert_eq!(adjust(std::hint::black_box(1)), 2);
    assert_eq!(adjust(std::hint::black_box(2)), 1);
    assert_eq!(adjust(std::hint::black_box(3)), 4);
}
"""
    (root / "inline.rs").write_text(inline)
    run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
        "-Zno-profiler-runtime", "-Clinker=gcc", "-Clinker-features=-lld",
        "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"), "-Copt-level=3",
        "-Zinline-mir=yes", "--remap-path-prefix=" + tmp + "=/project", "inline.rs")
    run("./inline")
    if not {
        "SF:/project/inline.rs", "DA:2,3", "DA:4,1", "DA:6,2",
        "FN:2,inline::adjust", "FNDA:3,inline::adjust", "FNF:2", "FNH:2",
    } <= set(report["lcov"](root)):
        raise SystemExit("Incorrect source counts for inlined function")


    # Two short-circuit operands share a line. Distinguish an untaken edge
    # of an executed branch from both edges of an unused function.
    (root / "branch.rs").write_text("""#[inline(never)]
fn check(n: u32) -> bool {
    let flag = n == 0;
    if n > 0 && n < 3 {
        if n == 2 { return false; }
        return true;
    }
    flag
}
#[allow(dead_code)]
fn unused(n: u32) -> bool {
    if n == 0 { return false; }
    true
}
fn main() {
    for n in std::hint::black_box([0,1,3]) {
        std::hint::black_box(check(n));
    }
}
""")
    for level in ("branch", "condition"):
        for opt in (0, 3):
            for path in root.glob("regions.*"):
                path.unlink()
            run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
                f"-Zcoverage-options={level}", "-Zno-profiler-runtime", "-Clinker=gcc",
                "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"),
                f"-Copt-level={opt}", "--remap-path-prefix=" + tmp + "=/project", "branch.rs")
            for i in (1, 2):
                run("./branch")
                lines = list(report["lcov"](root))
                if not {
                    f"FNDA:{3*i},branch::check", "FNDA:0,branch::unused",
                    f"FNDA:{i},branch::main", "FNF:3", "FNH:2",
                } <= set(lines):
                    raise SystemExit(f"Unexpected {level} function counts at O{opt}, run {i}")
                branches = [line for line in lines if line.startswith("BR")]
                if branches != [
                    f"BRDA:4,0,0,{2*i}", f"BRDA:4,0,1,{i}",
                    f"BRDA:4,1,0,{i}", f"BRDA:4,1,1,{i}",
                    "BRDA:5,2,0,0", f"BRDA:5,2,1,{i}",
                    "BRDA:12,3,0,-", "BRDA:12,3,1,-", "BRF:8", "BRH:5",
                ]:
                    raise SystemExit(f"Unexpected {level} counts at O{opt}, run {i}")

    # One source function, two type instantiations. Its loop visits the
    # declaration line more than once per call.
    (root / "calls.rs").write_text("""#[inline(never)]
fn repeat<T: Copy>(x: T) { for _ in 0..9 { std::hint::black_box(x); } }
fn main() {
    repeat(1u8);
    repeat(1u16);
    repeat(2u16);
}
""")
    for path in root.glob("regions.*"):
        path.unlink()
    run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
        "-Zno-profiler-runtime", "-Clinker=gcc", "-Clinker-features=-lld",
        "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"), "calls.rs")
    run("./calls")
    if not {"FNDA:3,calls::repeat", "FNF:2", "FNH:2"} <= set(report["lcov"](root)):
        raise SystemExit("Incorrect generic function entry counts")

    # A lazy expression used as a value only branches on its LHS. At
    # condition level rustc adds an artificial branch for its final RHS.
    lazy = """#[inline(never)]
fn both(a: bool, b: bool) -> bool {
    let result = a && b;
    result
}
fn main() {
    std::hint::black_box(both(false, true));
    std::hint::black_box(both(true, false));
    std::hint::black_box(both(true, true));
    std::hint::black_box(pred(None, true));
    std::hint::black_box(pred(Some(false), false));
    std::hint::black_box(pred(Some(false), true));
    std::hint::black_box(pred(Some(true), false));
}
#[inline(never)]
fn pred(value: Option<bool>, b: bool) -> bool {
    let Some(v) = value else { return false; };
    if !v || b { return true; }
    false
}
"""
    (root / "lazy.rs").write_text(lazy)
    for level in ("branch", "condition"):
        for path in root.glob("regions.*"):
            path.unlink()
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
            f"-Zcoverage-options={level}", "-Zno-profiler-runtime", "-Clinker=gcc",
            "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"),
            "--remap-path-prefix=" + tmp + "=/project", "lazy.rs")
        run("./lazy")
        spans = report["span_report"](root)["files"]
        if len(spans) != 1 or spans[0]["path"] != "/project/lazy.rs":
            raise SystemExit("Unexpected lazy condition source")
        actual = []
        for edge in spans[0]["branches"]:
            line = edge["start_line"]
            if edge["end_line"] != line:
                raise SystemExit("Unexpected multiline condition")
            operand = lazy.splitlines()[line - 1].encode()[edge["start_byte"]:edge["end_byte"]]
            actual.append((line, operand, edge["true_hits"], edge["false_hits"]))
        expected = [(3, b"a", 2, 1)]
        if level == "condition":
            expected.append((3, b"b", 1, 1))
        # A failed pattern skips both operands. The negation reverses the
        # value of v, and a true LHS prevents evaluation of the OR's RHS.
        expected.extend([(17, b"Some(v)", 3, 1), (18, b"!v", 2, 1), (18, b"b", 0, 1)])
        if actual != expected or f"BRF:{2 * len(expected)}" not in report["lcov"](root):
            raise SystemExit(f"Incorrect short-circuit counts for {level} coverage")

    # Cargo compiles each member in its own working directory. Collect
    # both from the workspace, including a real file named like a doctest.
    fixture = "src/rustdoctest-fixtures/doctest_runner_2024.rs"
    members = ("alpha", "beta")
    expected = {f"{m}/{path}" for m in members for path in ("src/main.rs", fixture)}
    for member in members:
        directory = root / member
        (directory / fixture).parent.mkdir(parents=True)
        (directory / fixture).write_text("""#[inline(never)]
fn choose(value: bool) -> u8 {
    if value { 1 } else { 0 }
}
""")
        # Neither live counters nor the dead-code CGU may bring excluded
        # files into either the raw or source-filtered workspace report.
        (directory / "src/excluded.rs").write_text("""#[coverage(off)]
pub fn active() -> bool { std::hint::black_box(true) }
#[coverage(off)]
pub fn unused<T>(value: T) -> T { value }
""")
        (directory / "src/main.rs").write_text("""#![feature(coverage_attribute)]
#![allow(dead_code)]
mod excluded;
include!("rustdoctest-fixtures/doctest_runner_2024.rs");
fn main() { std::hint::black_box(choose(excluded::active())); }
""")
    for remap in ([], ["--remap-path-prefix=" + tmp + "=."]):
        for path in root.glob("regions.*"):
            path.unlink()
        for member in members:
            run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
                "-Zcoverage-options=branch", "-Zno-profiler-runtime", "-Clinker=gcc",
                "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", *counter_flags("../collector.o"),
                "--crate-name", member, *remap, "src/main.rs", cwd=root / member)
            run(root / member / member)
        previous = Path.cwd()
        try:
            os.chdir(root)
            raw = {Path(file["path"]) for file in report["span_report"](root)["files"]}
            prefix = Path(".") if remap else root
            if raw != {prefix / name for name in expected}:
                raise SystemExit("Incorrect workspace coverage source paths")
            files = report["span_report"](root, root)["files"]
            names = {line[3:] for line in report["lcov"](root, root) if line.startswith("SF:")}
        finally:
            os.chdir(previous)
        if names != expected or {file["path"] for file in files} != expected:
            raise SystemExit("Missing workspace coverage after source filtering")
        for file in files:
            if file["path"].endswith(fixture):
                branches = [(b["start_line"], b["true_hits"], b["false_hits"]) for b in file["branches"]]
                if branches != [(3, 1, 0)]:
                    raise SystemExit("Incorrect branch locations for included source")

    # Reproduce rustdoc's standalone stdin protocol. Two snippets have
    # identical crate and function names but distinct original locations.
    for path in root.glob("regions.*"):
        path.unlink()
    snippet = """fn main() {
    if std::hint::black_box(true) { std::hint::black_box(42); }
}
"""
    (root / "guide.md").write_text(("```rust\n" + snippet + "```\n") * 2)
    for offset, padding in ((-2, 3), (6, 0)):
        doc_env = dict(env, UNSTABLE_RUSTDOC_TEST_PATH="guide.md", UNSTABLE_RUSTDOC_TEST_LINE=str(offset))
        subprocess.run([
            compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
            "-Zcoverage-options=branch", "-Zno-profiler-runtime", "-Clinker=gcc",
            "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"),
            "--remap-path-prefix=" + tmp + "=/project", "--remap-path-scope=coverage",
            "--crate-name", "snippet", "-o", "snippet", "-",
        ], input=("\n" * padding + snippet).encode(), cwd=root, env=doc_env, check=True, timeout=120)
        run("./snippet")
    lines = set(report["lcov"](root))
    if not {"SF:/project/guide.md", "FNDA:1,snippet::main@2", "FNDA:1,snippet::main@7",
            "FNF:2", "FNH:2", "DA:3,1", "DA:8,1"} <= lines:
        raise SystemExit("Incorrect standalone doctest source lines or function counts")
    files = report["span_report"](root)["files"]
    if len(files) != 1 or [(b["start_line"], b["true_hits"], b["false_hits"])
                           for b in files[0]["branches"]] != [(3, 1, 0), (8, 1, 0)]:
        raise SystemExit("Incorrect standalone doctest branch offsets")

    # A unit test and its integration-test dependency can have identical
    # def paths for different cfg-selected definitions in the same file.
    for path in root.glob("regions.*"):
        path.unlink()
    (root / "variants.rs").write_text("""#[cfg(unit)]
fn pick() -> u8 { 1 }
#[cfg(not(unit))]
fn pick() -> u8 { 2 }
fn main() {
    if std::hint::black_box(cfg!(unit)) { std::hint::black_box(pick()); }
}
""")
    for flags in ([], ["--cfg", "unit"]):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
            "-Zno-profiler-runtime", "-Clinker=gcc", "-Clinker-features=-lld",
            "-Clink-arg=-fuse-ld=bfd", *counter_flags("collector.o"), *flags, "variants.rs")
        run("./variants")
    lines = set(report["lcov"](root))
    if not {"FNDA:1,variants::pick@2:0", "FNDA:0,variants::pick@4:0",
            "FNDA:2,variants::main", "FNF:3", "FNH:2"} <= lines:
        raise SystemExit("Merged distinct cfg-selected function definitions")
