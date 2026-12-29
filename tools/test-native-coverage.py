"""Run a multithreaded coverage probe with the selected compiler and GNU ld."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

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

    def run(*cmd):
        subprocess.run(cmd, cwd=root, env=env, check=True, timeout=120)

    run("gcc", "-Wall", "-Wextra", "-Werror", "-fPIC", "-c",
        tools / "native-coverage.c", "-o", "collector.o")
    for opt in (0, 3):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cinstrument-coverage",
            "-Zno-profiler-runtime", "-Clinker=gcc", "-Clinker-features=-lld",
            "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=collector.o", "-Ccodegen-units=2",
            f"-Copt-level={opt}", "--remap-path-prefix=" + tmp + "=/project", "probe.rs")
        for i in (1, 2):
            run("./probe")
            lines = list(report["lcov"](root))
            if not {"SF:/project/probe.rs", f"DA:4,{20000*i}", "DA:6,0"} <= set(lines):
                raise SystemExit(f"Unexpected Rustle coverage totals at O{opt}, run {i}")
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
        "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=collector.o", "-Copt-level=3",
        "-Zinline-mir=yes", "--remap-path-prefix=" + tmp + "=/project", "inline.rs")
    run("./inline")
    if not {"SF:/project/inline.rs", "DA:2,3", "DA:4,1", "DA:6,2"} <= set(report["lcov"](root)):
        raise SystemExit("Incorrect source counts for inlined function")
