"""Verify native DWARF path discriminators and original source coordinates."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

compiler, backend = sys.argv[1:]
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
source = """#![no_std]
unsafe extern "C" { fn left(x: i32) -> i32; fn right(x: i32) -> i32; }
#[unsafe(no_mangle)]
pub unsafe extern "C" fn rustle_path(x: i32) -> i32 {
    unsafe { if x > 0 { left(x) } else { right(x) } }
}
"""
branch = "    unsafe {"
line = source[:source.index(branch)].count("\n") + 1
columns = {source.splitlines()[line - 1].index(call) + 1 for call in ("left(", "right(")}


def run(*args):
    return subprocess.check_output(args, text=True, env=env, timeout=60)


def check(root, version, level, enabled):
    src = root / "paths.rs"
    obj = root / "paths.o"
    src.write_text(source)
    run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
        "--emit=obj", "-Ccodegen-units=1", "-Cpanic=abort", f"-Cdebuginfo={level}",
        f"-Cdwarf-version={version}", "-Zdebuginfo-for-profiling=" + ("yes" if enabled else "no"),
        src, "-o", obj)
    raw = run("readelf", "--debug-dump=rawline", obj)
    if not columns.issubset({int(c) for c in re.findall(r"Set column to (\d+)", raw)}):
        raise SystemExit("Lost the original call columns in the line table")
    disassembly = run("objdump", "-d", "--disassemble=rustle_path", obj)
    section, = re.findall(r"Disassembly of section (\S+):\s*\n[0-9a-f]+ <rustle_path>:", disassembly)
    calls = re.findall(r"(?m)^\s*([0-9a-f]+):.*\bcallq?\s", disassembly)
    if len(calls) != 2:
        raise SystemExit("Expected two machine-code calls in the branch fixture")
    rows = run("addr2line", "-e", obj, "-j", section, *calls).splitlines()
    paths = []
    for row in rows:
        match = re.search(rf"paths\.rs:{line}(?: \(discriminator (\d+)\))?$", row)
        if not match:
            raise SystemExit("Incorrect source line for a profiled branch")
        paths.append(int(match[1] or 0))
    if enabled and version >= 4:
        if len(set(paths)) != 2:
            raise SystemExit("Distinct same-line call sites share a discriminator")
    elif any(paths) or "set Discriminator" in raw:
        raise SystemExit("Unexpected path discriminator without DWARF 4+ profiling")
    return paths, re.findall(r"set Discriminator to (\d+)", raw)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    check(root, 3, "2", True)
    for version, level in ((4, "2"), (5, "line-tables-only")):
        check(root, version, level, False)
        first = check(root, version, level, True)
        if check(root, version, level, True) != first:
            raise SystemExit("Profiling discriminator assignment was not deterministic")
