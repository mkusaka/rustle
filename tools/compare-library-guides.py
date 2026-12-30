"""Compare standard library doctests on a pinned host."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def guides(library):
    for crate in ("core", "alloc", "std"):
        src = library / crate / "src"
        if not src.is_dir():
            raise ValueError(f"missing rust-src for {crate}")
        for path in sorted([*src.glob("*.rs"), *src.glob("*/mod.rs")]):
            lines = path.read_text().splitlines()
            start = next((i for i, line in enumerate(lines) if line.startswith("//!")), None)
            if start is None or any(s.strip() and not s.startswith("//") for s in lines[:start]):
                continue
            end = start
            while end < len(lines) and lines[end].startswith("//!"):
                end += 1
            content = "\n".join(lines[start:end])
            if "```" in content:
                name = path.parent.name if path.name == "mod.rs" else path.stem
                yield f"pub mod {crate}_{name} {{\n{content}\n}}\n"


COROUTINES = {
    "ops/coroutine.rs": "resume",
    "pin.rs": "pinned_borrow",
    "iter/sources/from_coroutine.rs": "iterator",
    "iter/sources/generator.rs": "generator_macro",
}


def coroutine_examples(library):
    # Select only complete, runnable Rust fences from the pinned item docs.
    # Preserve every line, including hidden setup read by rustdoc.
    for filename, name in COROUTINES.items():
        lines = (library / "core/src" / filename).read_text().splitlines()
        examples = []
        block = []
        for line in lines:
            if not line.startswith("///"):
                block = []
            elif not block and line.startswith("/// ```"):
                block = [line]
            elif block:
                block.append(line)
                if line == "/// ```":
                    if block[0] in ("/// ```", "/// ```rust") and any(
                        item in ("/// #![feature(coroutines)]", "/// #![feature(iter_macro, coroutines)]")
                        for item in block
                    ):
                        examples.append("\n".join(block))
                    block = []
        if len(examples) != 1:
            raise ValueError(f"expected one runnable coroutine example in {filename}")
        yield f"{examples[0]}\npub mod {name} {{}}\n"


def results(output):
    tests = {}
    total = passed = ignored = 0
    for line in output.splitlines():
        if not line.startswith("{"):
            continue
        row = json.loads(line)
        if row["type"] == "suite":
            if row["event"] == "started":
                total += row["test_count"]
            elif row["event"] == "ok":
                passed += row["passed"]
                ignored += row["ignored"]
        if row["type"] == "test" and row["event"] != "started":
            name = row["name"]
            if name in tests or row["event"] not in ("ok", "ignored"):
                raise ValueError("duplicate or failing doctest")
            tests[name] = row["event"]
    if not passed or total != len(tests) or Counter(tests.values()) != Counter(ok=passed, ignored=ignored):
        raise ValueError("incomplete doctest report")
    return tests


def run(compiler, backend, source):
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "guides.rs").write_text(source)
        wrapper = work / "builder"
        wrapper.write_text("""#!/bin/sh
set -eu
echo build >> "$GUIDE_TRACE"
exec "$GUIDE_RUSTC" "-Zcodegen-backend=$GUIDE_BACKEND" "$@"
""")
        wrapper.chmod(0o700)
        trace = work / "trace"
        cmd = [compiler.with_name("rustdoc"), "--test", "--edition=2024",
               "-Zunstable-options", "--test-builder", wrapper,
               "--test-args=-Zunstable-options", "--test-args=--format=json",
               "--test-args=--test-threads=1", "guides.rs"]
        env = dict(os.environ, GUIDE_TRACE=str(trace), GUIDE_RUSTC=str(compiler),
                   GUIDE_BACKEND=str(backend))
        proc = subprocess.run(cmd, cwd=work, env=env, text=True, capture_output=True, timeout=600)
        if proc.returncode:
            for line in proc.stdout.splitlines():
                if line.startswith("{") and (row := json.loads(line)).get("event") == "failed":
                    print(row.get("name", "suite failed"))
            raise RuntimeError("rustdoc failed on " + ("control" if backend == "llvm" else "candidate"))
        if not trace.is_file() or not trace.stat().st_size:
            raise RuntimeError("rustdoc did not invoke the selected builder")
        return results(proc.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("backend", type=Path, nargs="?")
    parser.add_argument("--coroutines", action="store_true",
                        help="compare four coroutine examples instead of the module guides")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--control-only", action="store_true")
    mode.add_argument("--expect", help="run only the candidate and compare the control digest")
    args = parser.parse_args()
    compiler = args.compiler.resolve(strict=True)
    if args.control_only != (args.backend is None):
        parser.error("provide a backend except with --control-only")
    root = subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip()
    selected = coroutine_examples if args.coroutines else guides
    modules = list(selected(Path(root) / "lib/rustlib/src/rust/library"))
    source = "".join(modules)
    if args.expect is None:
        control = run(compiler, "llvm", source)
    if args.control_only:
        tests = control
    else:
        tests = run(compiler, args.backend.resolve(strict=True), source)
        if args.expect is None and tests != control:
            raise SystemExit("library guide results differ")
    if args.coroutines and Counter(tests.values()) != Counter(ok=len(COROUTINES)):
        raise SystemExit("expected all four coroutine doctests to run successfully")
    digest = hashlib.sha256(json.dumps(tests, sort_keys=True).encode()).hexdigest()
    if args.expect is not None and digest != args.expect:
        raise SystemExit("library guide control digest mismatch")
    print(json.dumps(dict(modules=len(modules), digest=digest, **Counter(tests.values())), sort_keys=True))


if __name__ == "__main__":
    main()
