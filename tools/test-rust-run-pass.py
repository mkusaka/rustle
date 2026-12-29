#!/usr/bin/env python3
"""Build and execute a pinned subset of standalone rustc UI run-pass fixtures."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AUDIT = runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]
SHA256 = "6a29f7a52fcbd208ecfecd3774d7d6fa9a40f862460168dd05e584487bbefc71"
CASES = """
abi/abi-sysv64-register-usage.rs
abi/custom.rs
abi/extern/extern-call-direct.rs
abi/homogenous-floats-target-feature-mixup.rs
abi/nullable-pointer-ffi-compat.rs
abi/numbers-arithmetic/float-struct.rs
abi/rust-preserve-none-cc.rs
asm/empty_global_asm.rs
asm/may_unwind.rs
asm/simple_global_asm.rs
asm/x86_64/const.rs
asm/x86_64/global_asm_escape.rs
asm/x86_64/goto.rs
asm/x86_64/may_unwind.rs
asm/x86_64/multiple-clobber-abi.rs
asm/x86_64/sym.rs
associated-types/assoc-type-projection-in-default-method.rs
associated-types/associated-types-doubleendediterator-object.rs
async-await/for-await.rs
async-await/in-trait/async-default-fn-overridden.rs
closures/2229_closure_analysis/capture-enum-field.rs
closures/closure-mut-argument-6153.rs
closures/closure_no_cap_coerce_many_run_pass.rs
closures/issue-22864-2.rs
closures/move-closure-is-send.rs
coercion/coerce-reborrow-mut-vec-arg.rs
coercion/coerce-trait-object-removes-send-bound.rs
const-generics/coerce_unsized_array.rs
const-generics/defaults/trait_objects.rs
consts/bswap-const.rs
consts/const-autoderef.rs
consts/const-eval/c-variadic.rs
consts/const-eval/heap/alloc_intrinsic_nontransient.rs
consts/const-eval/heap/alloc_intrinsic_transient.rs
consts/const-eval/heap/alloc_intrinsic_zero_sized.rs
consts/const-eval/heap/dealloc_intrinsic.rs
consts/const-eval/heap/dealloc_intrinsic_zero_sized.rs
consts/const-eval/heap/make-global.rs
consts/const-eval/ptr_fragments.rs
consts/const-eval/simd/insert_extract.rs
consts/const-vecs-and-slices.rs
consts/issue-105536-const-val-roundtrip-ptr-eq.rs
coroutine/drop-and-replace.rs
coroutine/gen_block_panic.rs
coroutine/panic-drops-resume.rs
coroutine/panic-drops.rs
coroutine/panic-safe.rs
coroutine/pin-box-coroutine.rs
coroutine/resume-after-return.rs
coroutine/size-moved-locals.rs
drop/array-partial-move-drop-order.rs
drop/drop-once-on-move.rs
drop/drop-once-on-panic.rs
drop/drop-struct-as-object.rs
drop/drop-trait-enum.rs
drop/dynamic-drop-async.rs
drop/enum-destructor-on-unwind.rs
drop/move-closure-drop-on-unwind.rs
drop/panic-during-drop-14875.rs
drop/panic-during-slice-init.rs
drop/repeat-drop.rs
drop/terminate-in-initializer.rs
generic-associated-types/streaming_iterator.rs
impl-trait/impl_fn_associativity.rs
intrinsics/const-eval-select-x86_64.rs
intrinsics/const-eval-select.rs
intrinsics/intrinsic-alignment.rs
intrinsics/intrinsic-assume.rs
intrinsics/intrinsic-atomics.rs
intrinsics/intrinsic-fmuladd.rs
intrinsics/intrinsic-raw_eq-const.rs
intrinsics/intrinsic-unreachable.rs
intrinsics/intrinsic-volatile.rs
intrinsics/intrinsics-integer.rs
intrinsics/intrinsics-math.rs
intrinsics/volatile-composite-types.rs
intrinsics/volatile-zst-intrinsics.rs
layout/issue-112048-unsizing-niche.rs
layout/null-pointer-optimization-sizes.rs
macros/for-loop-macro-rules-hygiene.rs
mir/mir_assign_eval_order.rs
mir/mir_codegen_array.rs
mir/mir_drop_order.rs
mir/mir_let_chains_drop_order.rs
packed/packed-struct-drop-aligned.rs
pattern/bindings-after-at/or-patterns-slice-patterns.rs
repr/aligned_enum_cast.rs
simd/array-type.rs
specialization/specialization-default-methods.rs
traits/bound/in-arc.rs
traits/clone-unwind-rc-cleanup.rs
traits/coerce-diverging-through-from.rs
traits/trait-object-mut-to-shared-coercion.rs
typeck/typeck-closure-to-unsafe-fn-ptr.rs
union/union-generic-rpass.rs
unsized-locals/box-fnonce.rs
unsized-locals/track-caller-vtable-shim.rs
unsized-locals/unsized-exprs-rpass.rs
unsized-locals/unsized-index.rs
unsized-locals/unsized-parameters.rs
""".split()


def read_cases(archive):
    wanted = {"rustc-nightly-src/tests/ui/" + name: name for name in CASES}
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise RuntimeError("Rust source archive checksum mismatch")
        stream.seek(0)
        sources = {}
        with tarfile.open(fileobj=stream, mode="r|xz") as tar:
            for member in tar:
                # Avoid retaining the full archive index on Python 3.12.
                tar.members.clear()
                if member.name in wanted and member.isfile():
                    sources[wanted.pop(member.name)] = tar.extractfile(member).read()
                    if not wanted:
                        break
    if wanted:
        raise RuntimeError("Incomplete run-pass archive")
    return sources


def edition(source):
    # Only self-contained, single-revision tests on x86_64 Linux.
    directives = re.findall(r"^//@\s*(.+)$", source.decode(), re.M)
    year = "2015"
    if "run-pass" not in directives:
        raise RuntimeError("Expected a run-pass test")
    for line in directives:
        if match := re.fullmatch(r"edition:\s*(2015|2018|2021|2024)", line):
            year = match[1]
        elif line not in {
            "run-pass", "only-x86_64", "only-linux", "only-x86_64-unknown-linux-gnu",
            "needs-asm-support", "needs-threads", "needs-subprocess", "needs-unwind",
            "ignore-backends: gcc", "ignore-android", "ignore-arm", "ignore-aarch64",
        } and not line.startswith(("needs-unwind ", "ignore-i586 ", "ignore-emscripten ",
                                   "reference: ")):
            raise RuntimeError("Unhandled compiletest directive")
    return year


def normalize_thread_ids(stderr):
    # Keep thread identity, message, source location and ordering. Only OS
    # thread numbers in the default panic hook differ between executions.
    threads = {}

    def thread(match):
        index = threads.setdefault(match[2], len(threads))
        return match[1] + str(index).encode() + match[3]

    return re.sub(rb"^(thread '[^'\r\n]*' \()([0-9]+)(\) panicked at )", thread, stderr, flags=re.M)


def build_and_run(root, command, env):
    label = "nightly" if command[0] == "cargo" else "rustle"
    build = subprocess.run([*command, "build", "--offline", "--locked", "--message-format=json"],
                           cwd=root, env=env, capture_output=True, timeout=180)
    if build.returncode:
        raise RuntimeError(f"{label} build failed ({build.returncode})")
    artifacts = [json.loads(line) for line in build.stdout.splitlines() if line.startswith(b"{")]
    exe, = [event["executable"] for event in artifacts if event.get("executable")]
    result = subprocess.run([exe], cwd=root, env=dict(env, RUST_BACKTRACE="0"),
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    if result.returncode:
        raise RuntimeError(f"{label} run failed ({result.returncode})")
    return (result.stdout, normalize_thread_ids(result.stderr)), build.stderr


def compare(source, host, product):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "src").mkdir()
        (root / "src/main.rs").write_bytes(source)
        (root / "Cargo.toml").write_text(
            '[package]\nname="ui_probe"\nversion="0.1.0"\nedition="' + edition(source) + '"\n[workspace]\n')
        (root / "Cargo.lock").write_text(
            'version = 4\n\n[[package]]\nname = "ui_probe"\nversion = "0.1.0"\n')
        control = {key: val for key, val in os.environ.items()
                   if not key.startswith(("RUSTC", "RUSTDOC", "RUSTLE_", "CARGO_BUILD_",
                                          "CARGO_PROFILE_", "CARGO_ENCODED_"))
                   and key not in ("CARGO", "RUSTFLAGS", "RUSTUP_TOOLCHAIN",
                                   "LD_DEBUG", "LD_DEBUG_OUTPUT", "LD_LIBRARY_PATH")}
        control.update(CARGO_TARGET_DIR=str(root / "control"), CARGO_INCREMENTAL="0",
                       CARGO_PROFILE_DEV_DEBUG="0")
        expected, _ = build_and_run(root, ["cargo", AUDIT["NIGHTLY"]], control)
        logs = root / "logs"
        logs.mkdir()
        env = environment(host, product, False)
        env.update(CARGO_INCREMENTAL="0", LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"))
        actual, diagnostics = build_and_run(root, [host / "bin/cargo", "rustle"], env)
        AUDIT["audit_loader"](logs, True)
        traces = [json.loads(line[8:]) for line in diagnostics.splitlines() if line.startswith(b"rustle: {")]
        if not traces or any(t["backend"] != "cranelift" or t["llvm"] or t["llvm_items"] for t in traces):
            raise RuntimeError("missing Cranelift codegen or unexpected LLVM")
        if actual != expected:
            raise RuntimeError("stdout or stderr differs from nightly")
        return sum(t["rattle_functions"] for t in traces)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="2026-11-13 rustc-nightly-src.tar.xz")
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    opts = parser.parse_args()
    sources = read_cases(opts.archive)
    passed = quick = 0
    for name in CASES:
        try:
            quick += compare(sources[name], opts.host.resolve(), opts.portable.resolve())
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            print(f"FAILED {name}: {reason}", flush=True)
        else:
            passed += 1
            print(f"ok {name}", flush=True)
    print(json.dumps(dict(suite="rust-ui-run-pass", cases=len(CASES), passed=passed,
                          failed=len(CASES) - passed, quick_functions=quick)))
    if passed != len(CASES):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
