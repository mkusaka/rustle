#!/usr/bin/env python3
"""Compile and run a binary and libtest with an installed Ohm host and Rustle plugin."""
import argparse
import json
import os
from pathlib import Path
import runpy
import re
import subprocess
import tempfile

TRIPLE = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()
REVISION = b"0b38077174b1df40ae83c6f02897361f5af1d321"
UNEXPECTED = re.compile(rb"libLLVM|libclang|liblld|libLTO[.-]|LLVMgold[.-]|librustc_codegen_llvm|"
                        rb"libcompiler[-_]rt|not found", re.I)
SOURCE = """
fn answer() -> i32 {
    std::thread::spawn(|| {
        let mut numbers = vec![1, 20];
        for n in &mut numbers { *n *= 2; }
        numbers.into_iter().sum()
    }).join().unwrap()
}

fn main() { println!("{}", answer()); }

#[test]
fn threaded_answer() { assert_eq!(answer(), 42); }

#[test]
#[should_panic(expected = "ohm unwind")]
fn unwind() { panic!("ohm unwind"); }
"""


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def smoke(host, plugin, work):
    rustc = host / "bin/rustc"
    lib = host / "lib"
    target = lib / "rustlib" / TRIPLE / "lib"
    clif, = (target.parent / "codegen-backends").glob("librustc_codegen_cranelift*.so")
    require(plugin.name == "librustc_codegen_rustle.so", "Expected the staged Rustle dylib")
    clean = dict(PATH="/usr/bin:/bin", LC_ALL="C")
    compiler = dict(clean, RUSTC_BOOTSTRAP="1", LD_LIBRARY_PATH=f"{lib}:{target}")

    def run(label, cmd, env):
        proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, timeout=180)
        require(proc.returncode == 0, f"Ohm plugin {label} failed")
        return proc

    for file in (rustc, clif, plugin):
        deps = run("dependency probe", ["ldd", file], compiler).stdout
        require(not UNEXPECTED.search(deps) and b"=> " + os.fsencode(lib / "librustc_driver") in deps
                and b"=> " + os.fsencode(lib / "libstd-") in deps,
                "Expected packaged driver and host std without LLVM")
    version = run("version probe", [rustc, "-vV"], compiler).stdout
    require(b"commit-hash: " + REVISION + b"\n" in version and b"(ohm-1.100.0-18)" in version
            and b"Cranelift version: 0.135.0" in version and b"LLVM version:" not in version,
            "Expected the pinned Ohm Cranelift host")
    require(b"RUSTLE_RUSTC_V1\0" + version + b"\0" in plugin.read_bytes(),
            "Rustle plugin was built for another compiler")
    symbols = run("export check", ["readelf", "--dyn-syms", "--wide", plugin], clean).stdout
    require(b"RUSTLE_CLIF_V1" in symbols and b"RUSTLE_LLVM_V1" not in symbols,
            "Expected a Cranelift-only Rustle plugin")
    rejected = subprocess.run([rustc, "-Zcodegen-backend=llvm", "-vV"], cwd=work,
                              env=compiler, capture_output=True, timeout=60)
    require(rejected.returncode != 0, "LLVM backend unexpectedly available")

    (work / "probe.rs").write_text(SOURCE)
    compiler.update(RUSTLE_ENGINE="cranelift", RUSTLE_HOSTED="1", RUSTLE_TRACE="1",
                    RUSTLE_CLIF_BACKEND=str(clif), LD_DEBUG="libs")
    dynamic_std = list(target.glob("libstd-*.so"))
    modes = [("program", []), ("suite", ["--test"])]
    if dynamic_std:
        modes.append(("shared", ["-Cprefer-dynamic=yes"]))
    for name, flags in modes:
        # Keep the compiler's host std out of the process loading target code.
        runtime = dict(clean, LD_LIBRARY_PATH=str(target)) if name == "shared" else clean
        cmd = [rustc, f"-Zcodegen-backend={plugin}", "--edition=2024", "-Cpanic=unwind",
               "-Clinker=gcc", *(["-Clinker-features=-lld"] if TRIPLE.startswith("x86_64-") else []), "-Clink-arg=-fuse-ld=bfd",
               "-Zbinary-dep-depinfo", f"--emit=dep-info={name}.d,link={name}", *flags, "probe.rs"]
        log = run(f"{name} compilation", cmd, compiler).stderr
        loaded = {line.split(b"calling init:", 1)[1].strip()
                  for line in log.splitlines() if b"calling init:" in line}
        require({os.fsencode(plugin), os.fsencode(clif)} <= loaded and
                not any(UNEXPECTED.search(path) for path in loaded),
                "Unexpected compiler plugin or runtime library loaded")
        traces = [json.loads(line[8:]) for line in log.splitlines() if line.startswith(b"rustle: {")]
        require(len(traces) == 1 and traces[0]["hosted"] and traces[0]["backend"] == "cranelift"
                and traces[0]["cranelift_items"] > 0 and traces[0]["llvm"] is False
                and traces[0]["llvm_items"] == 0, "Expected Rustle to codegen with Cranelift")
        deps = (work / f"{name}.d").read_bytes().replace(b"\\ ", b" ")
        require(os.fsencode(plugin) in deps and os.fsencode(target / "libstd-") in deps,
                "Missing plugin or target std in dep-info")
        binary = work / name
        linked = run("program dependency probe", ["ldd", binary], runtime).stdout
        require(not UNEXPECTED.search(linked), "Unexpected target program dependency")
        if name == "shared":
            require(b"=> " + os.fsencode(target / "libstd-") in linked,
                    "Expected the packaged target std dylib")
        output = run(name, [binary], runtime).stdout
        if name == "suite":
            require(b"2 passed; 0 failed" in output, "Ohm libtest did not run both tests")
        else:
            require(output == b"42\n", "Unexpected Ohm program result")
    print("Ohm Rustle plugin passed:", ", ".join(name for name, _ in modes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            smoke(args.host.resolve(strict=True), args.plugin.resolve(strict=True), Path(tmp))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        raise SystemExit("Could not validate Ohm plugin installation") from None
