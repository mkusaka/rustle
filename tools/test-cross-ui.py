"""Compare standalone upstream run-pass programs under a GNU Linux user emulator."""
import os
from pathlib import Path
import runpy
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
""".split()
ARM = ["asm/aarch64/" + name + ".rs" for name in ("const", "sym", "may_unwind", "llvm-58384", "type-f16")]
TARGETS = {"aarch64": "aarch64-unknown-linux-gnu", "riscv64": "riscv64gc-unknown-linux-gnu"}


def compare(plugin, arch, files):
    target = TARGETS[arch]
    sysroot = Path(subprocess.check_output(["rustc", ui["AUDIT"]["NIGHTLY"], "--print", "sysroot"],
                                           text=True).strip())
    libs = os.pathsep.join(filter(None, (str(sysroot / "lib"), os.getenv("LD_LIBRARY_PATH"))))
    env = dict(os.environ, LD_LIBRARY_PATH=libs, RUST_BACKTRACE="0")
    prefix = env.get(f"QEMU_{arch.upper()}_LD_PREFIX", "/usr/" + arch + "-linux-gnu")
    runner = ["qemu-" + arch, "-L", prefix]
    failed = []
    for name in COMMON + (ARM if arch == "aarch64" else []):
        source = files["ui/" + name]
        revision = arch if name == "asm/label-operand.rs" else ""
        year, flags = ui["options"](source, revision, target_arch=arch)
        try:
            with tempfile.TemporaryDirectory() as cwd:
                (Path(cwd) / "case.rs").write_bytes(source)
                outputs = []
                for backend in ("llvm", str(plugin)):
                    subprocess.run([sysroot / "bin/rustc", "case.rs", "--edition", year, "--target", target,
                                    "-Zcodegen-backend=" + backend, "-Clinker=" + arch + "-linux-gnu-gcc",
                                    "-Clink-arg=-fuse-ld=bfd", "-Awarnings", *flags, "-o", "program"],
                                   cwd=cwd, env=env, timeout=180, check=True)
                    result = subprocess.run([*runner, "./program"], cwd=cwd, env=env, capture_output=True,
                                            timeout=60, check=True)
                    outputs.append((result.stdout, ui["normalize_thread_ids"](result.stderr)))
                if outputs[0] != outputs[1]:
                    raise AssertionError("execution output differed")
            print(arch, name, "passed", flush=True)
        except (AssertionError, subprocess.SubprocessError) as error:
            print(arch, name, "LLVM" if backend == "llvm" else "Rustle", error, file=sys.stderr)
            if isinstance(error, subprocess.CalledProcessError) and error.stderr:
                sys.stderr.buffer.write(error.stderr)
            failed.append(name)
    if failed:
        raise SystemExit("Failed upstream cases: " + ", ".join(failed))


if __name__ == "__main__":
    plugin, archive = (Path(p).resolve(strict=True) for p in sys.argv[1:])
    sources = ui["extract_sources"](archive, ["ui/" + name for name in COMMON + ARM])
    for arch in TARGETS:
        compare(plugin, arch, sources)
