"""Compare pinned cross-target Cargo UI suites and stage native ELF checks."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import tempfile

tools = Path(__file__).resolve().parent
cross = runpy.run_path(str(tools / "test-cross-ui.py"))
ui = cross["ui"]
aux = runpy.run_path(str(tools / "rust-ui-aux.py"))


def execute(root, arch, case, sources, engine, sysroot, suite=aux, stage=None):
    name, _, revision = case.partition(":")
    target = cross["TARGETS"][arch]
    body = sources["ui/" + name]
    if stage is not None:
        year, flags = suite["options"](body, revision)
    elif revision:
        year, flags = suite["options"](body, revision, name)
        flags = list(flags)
    else:
        year, flags = ui["options"](suite["driver"](name, body), "", target_arch=arch)
    # This fixture asserts a fully qualified type name, including its crate.
    binary = Path(name).stem.replace("-", "_") if name == "type/issue-94187-verbose-type-name.rs" else "ui_probe"
    if stage is not None:
        binary = Path(name).stem.replace("-", "_")
    main = "ui/" + name
    (root / main).parent.mkdir(parents=True)
    (root / main).write_bytes(body)
    (root / "Cargo.toml").write_text(
        f'[package]\nname="ui_probe"\nversion="0.1.0"\nedition="{year}"\n[workspace]\n'
        f'[[bin]]\nname="{binary}"\npath="{main}"\n')
    (root / "Cargo.lock").write_text(
        'version = 4\n\n[[package]]\nname="ui_probe"\nversion="0.1.0"\n')
    if "stage" in suite:
        suite["stage"](root, name, sources)
    prefix = arch + "-linux-gnu-"
    if name.startswith("abi/") or name == "proc-macro/macros-in-extern.rs":
        (root / "helper.c").write_bytes(sources["auxiliary/rust_test_helpers.c"])
        for command in ([prefix + "gcc", "-fPIC", "-c", "helper.c", "-o", "helper.o"],
                        [prefix + "ar", "rcs", "librust_test_helpers.a", "helper.o"]):
            subprocess.run(command, cwd=root, check=True, timeout=90)
        flags.append("-Lnative=" + str(root))
    if b"extern crate libc" in body:
        flags.extend(ui["libc_args"](sysroot, target))
    backend = "-Zcodegen-backend=" + str(engine)
    flags.extend([backend, "-Clinker=" + prefix + "gcc", "-Clink-arg=-fuse-ld=bfd"])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CARGO_", "RUSTC", "RUSTFLAGS"))}
    env.update(CARGO_HOME=str(root / "home"), CARGO_TARGET_DIR=str(root / "target"),
               CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags), CARGO_PROFILE_DEV_DEBUG="0",
               CARGO_INCREMENTAL="0", CARGO_BUILD_JOBS="1", RUSTC=str(sysroot / "bin/rustc"),
               LD_LIBRARY_PATH=str(sysroot / "lib") + os.pathsep + env.get("LD_LIBRARY_PATH", ""))
    command = [sysroot / "bin/cargo", "build", "--target", target, "--offline", "--locked",
               "-Zhost-config", "-Ztarget-applies-to-host", "--config", "target-applies-to-host=false",
               "--config", "host.rustflags=" + json.dumps([backend]), "-vv"]
    if "messages" in suite:
        command.append("--message-format=json")
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=300)
    if result.returncode:
        # Verbose Cargo traces may contain local paths and environment values.
        raise RuntimeError(f"Cargo build failed (exit {result.returncode})")
    lines = [line for line in result.stderr.splitlines() if b"Running " in line and b"--crate-name " in line]
    if not lines or any(backend.encode() not in line.partition(b"--crate-name ")[2] for line in lines):
        raise RuntimeError("missing backend in Cargo compiler invocation")
    if "messages" in suite:
        suite["messages"](name, map(json.loads, result.stdout.splitlines()), "cross-target")
    program = root / "target" / target / "debug" / binary
    if stage is not None:
        shutil.copy2(program, stage)
        return
    runner = [] if os.uname().machine == arch else ["qemu-" + arch, "-L",
             os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", "/usr/" + arch + "-linux-gnu")]
    command = [*runner, program]
    if runner and name == "intrinsics/panic-uninitialized-zeroed.rs":
        # This driver re-executes argv[0] for each expected panic. A host
        # launcher keeps the target executable intact without requiring binfmt.
        launcher = root / "reenter"
        argv = [*runner, "-0", launcher, program]
        launcher.write_text('#!/bin/sh\nexec ' + shlex.join(map(str, argv)) + ' "$@"\n')
        launcher.chmod(0o700)
        command = [launcher]
    result = subprocess.run(command, cwd=root, env=dict(env, RUST_BACKTRACE="0"),
                            capture_output=True, timeout=120, check=True)
    output = result.stdout, ui["normalize_thread_ids"](result.stderr)
    if "check" in suite:
        suite["check"](name, sources, [output], "cross-target")
    if "check_revision" in suite:
        suite["check_revision"](name, revision, sources, [output], "cross-target")
    return output


def compare(arch, plugin, names, sources, suite=aux):
    sysroot = Path(subprocess.check_output(["rustc", ui["AUDIT"]["NIGHTLY"], "--print", "sysroot"],
                                           text=True).strip())
    failed = []
    for name in names:
        try:
            results = []
            for engine in ("llvm", plugin):
                with tempfile.TemporaryDirectory() as folder:
                    results.append(execute(Path(folder), arch, name, sources, engine, sysroot, suite))
            source = name.partition(":")[0]
            if not ui["same_output"](source, results[1:], results[:1], source_path=("ui/" + source).encode()):
                raise RuntimeError("execution output differs")
            print(arch, name, "passed", flush=True)
        except (RuntimeError, subprocess.SubprocessError) as error:
            label = "LLVM" if engine == "llvm" else "Rustle"
            detail = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            print(arch, name, label, detail, flush=True)
            failed.append(name)
    print(f"{arch}: {len(names)-len(failed)} passed, {len(failed)} failed", flush=True)
    return failed


def stage_elf(directory, arch, plugin, sources, suite):
    names = suite["cross_cases"](arch, sources)
    sysroot = Path(subprocess.check_output(["rustc", ui["AUDIT"]["NIGHTLY"], "--print", "sysroot"],
                                           text=True).strip())
    directory.mkdir()
    labels = []
    for i, name in enumerate(names):
        print(arch, name, flush=True)
        labels.append(f"{i} {name}")
        for label, engine in (("LLVM", "llvm"), ("Rustle", plugin)):
            target = directory / str(i) / label
            target.mkdir(parents=True)
            with tempfile.TemporaryDirectory() as folder:
                execute(Path(folder), arch, name, sources, engine, sysroot, suite, target / "program")
    (directory / "cases").write_text("\n".join(labels) + "\n")
    script = directory / "run.sh"
    # Some drivers depend on current_exe() and kernel signal delivery.
    # Run on the target, preserving all binaries and unmodified output.
    script.write_text(r"""#!/bin/sh
set -eu
cd "$(dirname "$0")"
export LC_ALL=C RUST_BACKTRACE=0
ulimit -c 0
while read -r index name; do
    echo "$name"
    (
        cd "$index"
        for engine in LLVM Rustle; do
            (
                cd "$engine"
                ./program </dev/null >out 2>err || { cat out err >&2; exit 1; }
                sed -E "s/^(thread '[^']*' )\\([0-9]+\\)( panicked at )/\\1(tid)\\2/" err >stderr
                if [ "$name" = abi/stack-probes.rs:aarch64 ]; then
                    sed -E "s/^(thread '[^']*' )\\([0-9]+\\)( has overflowed its stack)$/\\1(tid)\\2/" out >stdout
                    test "$(grep -c '(tid) has overflowed its stack$' stdout)" -eq 2
                else
                    cp out stdout
                fi
            )
        done
        cmp LLVM/stdout Rustle/stdout
        cmp LLVM/stderr Rustle/stderr
    )
done <cases
echo "All ELF comparisons passed"
""")
    script.chmod(0o755)


def cases(suite, sources):
    names = sorted(suite["CASES"])
    if "expand" in suite:
        # The SIGPIPE child fixture explicitly ignores cross-compilation.
        names = [case for case in suite["expand"](sources)
                 if b"//@ ignore-cross-compile" not in sources["ui/" + case.partition(":")[0]]]
    return names


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--arch", choices=cross["TARGETS"], required=True)
    parser.add_argument("--suite", choices=("aux", "results", "revisions"), default="aux")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--stage-elf", type=Path, metavar="DIR",
                           help="write a new directory of ELF tests and a target-side run.sh")
    selection.add_argument("--case", action="append", help="run one relative UI case (repeatable)")
    selection.add_argument("--shard", nargs=2, type=int, metavar=("INDEX", "COUNT"))
    args = parser.parse_args()
    plugin = args.plugin.resolve(strict=True)
    if args.stage_elf:
        if args.suite != "aux":
            parser.error("--stage-elf selects a separate suite")
        suite = runpy.run_path(str(tools / "rust-ui-elf.py"))
        sources = ui["read_cases"](args.archive, suite["CASES"], suite)
        stage_elf(args.stage_elf, args.arch, plugin, sources, suite)
        raise SystemExit(0)
    suite = runpy.run_path(str(tools / f"rust-ui-{args.suite}.py"))
    sources = ui["read_cases"](args.archive, suite["CASES"], suite)
    available = cases(suite, sources)
    names = args.case or available
    if set(names) - set(available) or len(set(names)) != len(names):
        parser.error("expected distinct cases from the selected suite")
    if args.shard:
        index, count = args.shard
        if not 1 <= index <= count <= len(names):
            parser.error("expected 1 <= index <= count <= number of cases")
        names = names[index - 1::count]
    if compare(args.arch, plugin, names, sources, suite):
        raise SystemExit(1)
