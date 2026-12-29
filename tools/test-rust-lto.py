"""Link and execute pinned Rust LTO and backtrace fixtures with both native and LLVM backends."""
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


BACKTRACE = {
    "ui/backtrace/line-tables-only.rs": "ui/backtrace/auxiliary/line-tables-only-helper.rs",
    "ui/backtrace/dylib-dep.rs": "ui/backtrace/auxiliary/dylib-dep-helper.rs",
}
AUXILIARY = "ui/backtrace/auxiliary/dylib-dep-helper-aux.rs"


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
        if case in BACKTRACE:
            if case.endswith("line-tables-only.rs"):
                build(aux, "--crate-type=rlib")
                build(case, "--edition=2021", "-L", ".", "-o", "sample")
            else:
                build(aux)
                build(AUXILIARY, "--crate-name=auxiliary", "--crate-type=rlib")
                build(case, "-L", ".", "-ldylib_dep_helper", "-o", "sample")
                deps = subprocess.check_output(["readelf", "-d", "sample"], cwd=folder)
                if b"[libdylib_dep_helper.so]" not in deps:
                    raise RuntimeError("missing dynamic backtrace dependency")
        elif aux:
            build(aux, *(["--crate-type=dylib", "-Cprefer-dynamic"] if dynamic else []))
        if case not in BACKTRACE:
            build(case, "-L", ".", "-o", "sample", *(["-Cprefer-dynamic"] if dynamic else []))
        runtime = dict(env, LD_LIBRARY_PATH=os.pathsep.join([folder, env["LD_LIBRARY_PATH"]]))
        result = subprocess.run(["./sample"], cwd=folder, env=runtime, timeout=30, capture_output=True)
        if result.returncode:
            raise RuntimeError(f"execution exited {result.returncode}")
        stderr = result.stderr
        if case in BACKTRACE:
            # Upstream asserts on its own frames. Unrelated library frames
            # and inlining choices can differ between implementations.
            if case.endswith("line-tables-only.rs"):
                for fn, line in ((b"foo", 12), (b"bar", 8), (b"baz", 4)):
                    if not any(b"backtrace_with_" + fn + b"_in_it" in frame
                               and b'line-tables-only-helper.rs", line: %d }' % line in frame
                               for frame in stderr.splitlines()):
                        raise RuntimeError("missing line-table frame")
                return result.stdout, b""
            reports = stderr.split(b"looking for:\n")[1:]
            if len(reports) != 11:
                raise RuntimeError("missing dynamic backtraces")
            positions = []
            for report in reports:
                expected, _, trace = report.partition(b"found:\n")
                frames = re.findall(rb'file: "(?:\./)?([^"/]+)", line: (\d+)', trace)
                if not expected.strip() or any(tuple(pos.split(b":")) not in frames
                                               for pos in expected.split()):
                    raise RuntimeError("missing callback source location")
                positions.append(expected)
            return result.stdout, positions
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
    cases = {**SOURCES, **BACKTRACE}
    files = set(cases) | {aux for aux in cases.values() if aux} | {AUXILIARY}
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
    for case, aux in cases.items():
        try:
            label = "nightly"
            expected = execute(stock, control, sources, case, aux)
            label = "staged"
            if execute(native, staged, sources, case, aux) != expected:
                raise RuntimeError("output mismatch")
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            reason = "timeout" if isinstance(error, subprocess.TimeoutExpired) else str(error)
            failures.append(f"{case} {label} {reason}")
    print(json.dumps(dict(passed=len(cases) - len(failures), failures=failures)))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
