"""Compare cross-target UI programs that depend on auxiliary crates."""
import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

tools = Path(__file__).resolve().parent
cross = runpy.run_path(str(tools / "test-cross-ui.py"))
ui = cross["ui"]
aux = runpy.run_path(str(tools / "rust-ui-aux.py"))


def execute(root, arch, name, sources, engine, sysroot):
    target = cross["TARGETS"][arch]
    body = sources["ui/" + name]
    year, flags = ui["options"](aux["driver"](name, body), "", target_arch=arch)
    main = "ui/" + name
    (root / main).parent.mkdir(parents=True)
    (root / main).write_bytes(body)
    (root / "Cargo.toml").write_text(
        f'[package]\nname="ui_probe"\nversion="0.1.0"\nedition="{year}"\n[workspace]\n'
        f'[[bin]]\nname="ui_probe"\npath="{main}"\n')
    aux["stage"](root, name, sources)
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
    result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=300)
    if result.returncode:
        # Verbose Cargo traces may contain local paths and environment values.
        raise RuntimeError(f"Cargo build failed (exit {result.returncode})")
    lines = [line for line in result.stderr.splitlines() if b"Running " in line and b"--crate-name " in line]
    if not lines or any(backend.encode() not in line.partition(b"--crate-name ")[2] for line in lines):
        raise RuntimeError("missing backend in Cargo compiler invocation")
    program = root / "target" / target / "debug/ui_probe"
    runner = [] if os.uname().machine == arch else ["qemu-" + arch, "-L",
             os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", "/usr/" + arch + "-linux-gnu")]
    result = subprocess.run([*runner, program], cwd=root, env=dict(env, RUST_BACKTRACE="0"),
                            capture_output=True, timeout=120, check=True)
    return result.stdout, ui["normalize_thread_ids"](result.stderr)


def compare(arch, plugin, names, sources):
    sysroot = Path(subprocess.check_output(["rustc", ui["AUDIT"]["NIGHTLY"], "--print", "sysroot"],
                                           text=True).strip())
    failed = []
    for name in names:
        try:
            results = []
            for engine in ("llvm", plugin):
                with tempfile.TemporaryDirectory() as folder:
                    results.append(execute(Path(folder), arch, name, sources, engine, sysroot))
            if not ui["same_output"](name, results[1:], results[:1], source_path=("ui/" + name).encode()):
                raise RuntimeError("execution output differs")
            print(arch, name, "passed", flush=True)
        except (RuntimeError, subprocess.SubprocessError) as error:
            label = "LLVM" if engine == "llvm" else "Rustle"
            detail = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            print(arch, name, label, detail, flush=True)
            failed.append(name)
    print(f"{arch}: {len(names)-len(failed)} passed, {len(failed)} failed", flush=True)
    return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--arch", choices=cross["TARGETS"], required=True)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", action="append", help="run one relative UI path (repeatable)")
    selection.add_argument("--shard", nargs=2, type=int, metavar=("INDEX", "COUNT"))
    args = parser.parse_args()
    plugin = args.plugin.resolve(strict=True)
    names = args.case or sorted(aux["CASES"])
    if set(names) - aux["CASES"].keys() or len(set(names)) != len(names):
        parser.error("expected distinct paths from rust-ui-aux.py")
    if args.shard:
        index, count = args.shard
        if not 1 <= index <= count <= len(names):
            parser.error("expected 1 <= index <= count <= number of cases")
        names = names[index - 1::count]
    sources = ui["read_cases"](args.archive, names, aux)
    if compare(args.arch, plugin, names, sources):
        raise SystemExit(1)
