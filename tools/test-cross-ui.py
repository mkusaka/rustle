"""Compare standalone upstream run-pass and panic programs on native GNU/Linux or under QEMU."""
import argparse
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

ui = runpy.run_path(str(Path(__file__).with_name("test-rust-run-pass.py")))
COMMON = """
abi/extern/extern-call-direct.rs
abi/nullable-pointer-ffi-compat.rs
abi/numbers-arithmetic/float-struct.rs
associated-types/associated-types-doubleendediterator-object.rs
async-await/for-await.rs
async-await/in-trait/async-default-fn-overridden.rs
closures/2229_closure_analysis/capture-enum-field.rs
closures/closure_no_cap_coerce_many_run_pass.rs
coercion/coerce-reborrow-mut-vec-arg.rs
const-generics/coerce_unsized_array.rs
const-generics/const-generic-type_name.rs
consts/bswap-const.rs
consts/const-eval/c-variadic.rs
consts/const-eval/simd/insert_extract.rs
coroutine/panic-drops.rs
coroutine/pin-box-coroutine.rs
asm/label-operand.rs
drop/array-partial-move-drop-order.rs
drop/drop-once-on-panic.rs
drop/dynamic-drop-async.rs
drop/panic-during-slice-init.rs
drop/enum-destructor-on-unwind.rs
generic-associated-types/streaming_iterator.rs
intrinsics/intrinsic-atomics.rs
intrinsics/intrinsic-fmuladd.rs
intrinsics/volatile-composite-types.rs
layout/null-pointer-optimization-sizes.rs
mir/mir_assign_eval_order.rs
mir/mir_let_chains_drop_order.rs
packed/packed-struct-drop-aligned.rs
traits/clone-unwind-rc-cleanup.rs
traits/trait-object-mut-to-shared-coercion.rs
simd/array-type.rs
""".split() + list(ui["MODULES"])
ARM = ["asm/aarch64/" + name + ".rs" for name in ("const", "sym", "may_unwind", "llvm-58384", "type-f16")]
TARGETS = {"aarch64": "aarch64-unknown-linux-gnu", "riscv64": "riscv64gc-unknown-linux-gnu"}


def compare(plugin, arch, files, names):
    target = TARGETS[arch]
    sysroot = Path(subprocess.check_output(["rustc", ui["AUDIT"]["NIGHTLY"], "--print", "sysroot"],
                                           text=True).strip())
    libs = os.pathsep.join(filter(None, (str(sysroot / "lib"), os.getenv("LD_LIBRARY_PATH"))))
    env = dict(os.environ, LD_LIBRARY_PATH=libs, RUST_BACKTRACE="0")
    prefix = env.get(f"QEMU_{arch.upper()}_LD_PREFIX", "/usr/" + arch + "-linux-gnu")
    native = os.uname().machine == arch
    runner = [] if native else [shutil.which("qemu-" + arch) or "qemu-" + arch, "-L", prefix]
    linker = "gcc" if native else arch + "-linux-gnu-gcc"
    failed = []
    for name in names:
        source = files["ui/" + name]
        # rustc derives crate names used by type_name and module_path! from the input.
        filename = Path(name).name
        if name in ui["MODULES"]:
            # issue-26873 references its sibling tree by the directory's name.
            filename = "ui/" + ("imports/" + filename if name == ui["MULTIFILE"] else name)
        revision = arch if name == "asm/label-operand.rs" else ""
        directives, panic = ui["panic_requirements"](source)
        year, flags = ui["options"](directives, revision, target_arch=arch)
        if b"extern crate libc" in source:
            flags.extend(ui["libc_args"](sysroot, target))
        with tempfile.TemporaryDirectory() as root:
            outputs = []
            for label, backend in (("LLVM", "llvm"), ("Rustle", str(plugin))):
                # A run-pass case may create files or change its own input.
                # Neither backend should see the other run's artifacts.
                cwd = Path(root, label)
                cwd.mkdir()
                (cwd / filename).parent.mkdir(parents=True, exist_ok=True)
                (cwd / filename).write_bytes(source)
                for member in ui["module_files"](name):
                    (cwd / member).parent.mkdir(parents=True, exist_ok=True)
                    (cwd / member).write_bytes(files[member])
                binary = "./program"
                try:
                    subprocess.run([sysroot / "bin/rustc", "./" + filename, "--edition", year, "--target", target,
                                    "-Zcodegen-backend=" + backend, "-Clinker=" + linker,
                                    "-Clink-arg=-fuse-ld=bfd", "-Awarnings", *flags, "-o", binary],
                                   cwd=cwd, env=env, timeout=180, check=True)
                    if not (cwd / binary).is_file():
                        print(arch, name, label, "compiler produced no executable", file=sys.stderr)
                        continue
                    # This fixture's fifth child must fail to spawn "test".
                    # Its parent signals a failed assertion only through stdout.
                    no_runtime = name == "runtime/running-with-no-runtime.rs"
                    run_env = dict(env, PATH=str(cwd / "empty-path")) if no_runtime else env
                    result = subprocess.run([*runner, binary], cwd=cwd, env=run_env, capture_output=True,
                                            timeout=60, check=not panic)
                    if panic:
                        try:
                            ui["check_panic"](result.returncode, result.stderr, panic)
                        except RuntimeError as error:
                            print(arch, name, label, error, file=sys.stderr)
                            sys.stderr.buffer.write(result.stderr)
                            continue
                    if no_runtime and result.stdout:
                        print(arch, name, label, "no-runtime subprocess failed", file=sys.stderr)
                        continue
                    outputs.append((result.stdout, ui["normalize_thread_ids"](result.stderr)))
                except subprocess.SubprocessError as error:
                    print(arch, name, label, error, file=sys.stderr)
                    if getattr(error, "stderr", None):
                        sys.stderr.buffer.write(error.stderr)
            if len(outputs) != 2:
                failed.append(name)
            elif not ui["same_output"](name, [outputs[1]], [outputs[0]], source_path=("./" + filename).encode()):
                print(arch, name, "execution output differed", file=sys.stderr)
                failed.append(name)
            else:
                print(arch, name, "passed", flush=True)
    print(f"{arch}: {len(names) - len(failed)} passed, {len(failed)} failed", flush=True)
    return [arch + "/" + name for name in failed]


def select_process_cases(files, mode):
    if mode == "all":
        return files
    return {name: source for name, source in files.items()
            if any(line.startswith(b"//@") and line[3:].strip() == b"needs-subprocess"
                   for line in source.splitlines()) == (mode == "only")}


def shard(files, index, count):
    names = sorted(key.removeprefix("ui/") for key in files)
    if not 1 <= index <= count <= len(names):
        raise ValueError("Expected 1 <= shard index <= shard count <= number of cases")
    return names[index - 1::count]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--arch", choices=TARGETS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--panics", action="store_true", help="run standalone run-fail tests with literal diagnostics")
    mode.add_argument("--discover", action="store_true", help="run additional standalone UI tests")
    parser.add_argument("--subprocess", choices=("all", "only", "exclude"), default="all",
                        help="partition discovered tests by the needs-subprocess directive")
    parser.add_argument("--shard", nargs=2, type=int, metavar=("INDEX", "COUNT"),
                        help="run one interleaved shard of the discovered cases (one-based)")
    args = parser.parse_args()
    discover = args.discover or args.panics
    if discover and not args.arch:
        parser.error("--discover or --panics needs --arch for compiletest directive selection")
    if (args.shard or args.subprocess != "all") and not discover:
        parser.error("--shard and --subprocess require --discover or --panics")
    plugin = args.plugin.resolve(strict=True)
    if discover:
        sources = ui["discover"](args.archive, panics=args.panics, target_arch=args.arch)
        sources = select_process_cases(sources, args.subprocess)
        print(f"needs-subprocess={args.subprocess}: {len(sources)} cases before sharding", flush=True)
        names = shard(sources, *(args.shard or (1, 1)))
        failed = compare(plugin, args.arch, sources, names)
    else:
        sources = ui["read_cases"](args.archive, COMMON + ARM)
        failed = []
        for arch in ([args.arch] if args.arch else TARGETS):
            failed.extend(compare(plugin, arch, sources, COMMON + (ARM if arch == "aarch64" else [])))
    if failed:
        raise SystemExit("Failed upstream cases: " + ", ".join(failed))
