"""Link and execute pinned Rust LTO fixtures with both native and LLVM backends."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

RUNNER = runpy.run_path(str(Path(__file__).with_name("test-rust-run-pass.py")))
CASES = {
    "all-crates": None,
    "debuginfo-lto": "debuginfo-lto-aux",
    "dylib-works": "dylib",
    "fat-lto": None,
    "lto-many-codegen-units": None,
    "lto-rustc-loads-linker-plugin": "lto-rustc-loads-linker-plugin",
    "lto-still-runs-thread-dtors": None,
    "lto-thin-rustc-loads-linker-plugin": "lto-rustc-loads-linker-plugin",
    "msvc-imp-present": "msvc-imp-present",
    "thin-lto-global-allocator": None,
    "thin-lto-inlines": None,
    "thin-lto-inlines2": "thin-lto-inlines-aux",
    "weak-works": None,
}
SOURCES = {f"ui/lto/{k}.rs": f"ui/lto/auxiliary/{v}.rs" if v else None
           for k, v in CASES.items()}
SOURCES.update({f"ui/panic-runtime/lto-{mode}.rs": None for mode in ("abort", "unwind")})


def execute(compiler, env, sources, case, aux):
    with tempfile.TemporaryDirectory() as folder:
        def build(name, *args):
            source = sources[name]
            file = Path(name).name
            (Path(folder) / file).write_bytes(source)
            flags = re.findall(rb"^//@ compile-flags:(.*)$", source, re.M)
            command = [*compiler, "-Clinker=gcc", "-Clinker-features=-lld",
                       "-Clink-arg=-fuse-ld=bfd", file, *b" ".join(flags).decode().split(), *args]
            result = subprocess.run(command, cwd=folder, env=env, timeout=150, capture_output=True)
            if result.returncode:
                raise RuntimeError(f"compiling {name} exited {result.returncode}")

        dynamic = case == "ui/lto/dylib-works.rs"
        if aux:
            build(aux, *(["--crate-type=dylib", "-Cprefer-dynamic"] if dynamic else []))
        build(case, "-L", ".", "-o", "sample", *(["-Cprefer-dynamic"] if dynamic else []))
        runtime = dict(env, LD_LIBRARY_PATH=os.pathsep.join([folder, env["LD_LIBRARY_PATH"]]))
        result = subprocess.run(["./sample"], cwd=folder, env=runtime, timeout=30, capture_output=True)
        if result.returncode:
            raise RuntimeError(f"execution exited {result.returncode}")
        stderr = result.stderr
        if case == "ui/panic-runtime/lto-abort.rs":
            # The child has a different OS thread ID on each run.
            stderr = re.sub(rb"(?m)^thread 'main' \([0-9]+\) panicked at ", b"thread 'main' panicked at ", stderr)
            if b"try to catch me" not in stderr:
                raise RuntimeError("missing child panic")
        return result.stdout, stderr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("rustc", type=Path)
    parser.add_argument("backend", type=Path)
    parser.add_argument("--sysroot", type=Path)
    args = parser.parse_args()
    files = set(SOURCES) | {aux for aux in SOURCES.values() if aux}
    sources = RUNNER["extract_sources"](args.archive, files)
    control = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "LD_DEBUG", "LD_LIBRARY_PATH"))}
    control["RUSTC_BOOTSTRAP"] = "1"
    stock = ["rustc", RUNNER["AUDIT"]["NIGHTLY"]]
    target = subprocess.check_output([*stock, "--print", "target-libdir"], env=control, text=True)
    compiler = args.rustc.resolve(strict=True)
    host = compiler.parent.parent
    root = (args.sysroot or host).resolve(strict=True)
    libs = [host / "lib", root / "lib/rustlib/x86_64-unknown-linux-gnu/lib"]
    staged = dict(control, LD_LIBRARY_PATH=os.pathsep.join(map(str, libs)))
    control["LD_LIBRARY_PATH"] = target.strip()
    native = [compiler, f"-Zcodegen-backend={args.backend.resolve(strict=True)}", f"--sysroot={root}"]
    failures = []
    for case, aux in SOURCES.items():
        try:
            label = "nightly"
            expected = execute(stock, control, sources, case, aux)
            label = "staged"
            if execute(native, staged, sources, case, aux) != expected:
                raise RuntimeError("output mismatch")
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            reason = "timeout" if isinstance(error, subprocess.TimeoutExpired) else str(error)
            failures.append(f"{case} {label} {reason}")
    print(json.dumps(dict(passed=len(SOURCES) - len(failures), failures=failures)))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
