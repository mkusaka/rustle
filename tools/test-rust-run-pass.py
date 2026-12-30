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
import tempfile
import tarfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
AUDIT = runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]
SHA256 = "6a29f7a52fcbd208ecfecd3774d7d6fa9a40f862460168dd05e584487bbefc71"
CASES = """
c-variadic/naked.rs
c-variadic/same-program-multiple-abis-x86_64.rs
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
async-await/async-closures/c-fn-ptr-asyncfn.rs
async-await/async-closures/type-name.rs
async-await/async-fn-size-moved-locals.rs
async-await/async-fn-size-uninit-locals.rs
async-await/context-is-sorta-unwindsafe.rs
async-await/for-await-passthrough.rs
async-await/future-sizes/future-as-arg.rs
async-await/interior-with-const-generic-expr.rs
async-await/issue-73137.rs
async-await/issues/issue-55809.rs
async-await/multiple-lifetimes/elided.rs
async-await/multiple-lifetimes/fn-ptr.rs
async-await/multiple-lifetimes/named.rs
async-await/multiple-lifetimes/partial-relation.rs
async-await/multiple-lifetimes/ret-impl-trait-fg.rs
async-await/multiple-lifetimes/variance.rs
codegen/StackColoring-not-blowup-stack-issue-40883.rs
codegen/adt-nested-match-misopt.rs
codegen/alias-uninit-value.rs
codegen/arm-collect-into-vec-codegen-regression.rs
codegen/assign-expr-unit-type.rs
codegen/bitvec-to-bools-opt-miscompile.rs
codegen/box-deref-segfault-misopt.rs
codegen/box-str-drop-glue.rs
codegen/correctly-monomorphize-generic-drop-impl.rs
codegen/dont-miscompile-enums.rs
codegen/dont-roundup-dst-prefix-size-to-alignment.rs
codegen/dynamic-size-of-prefix-correctly-36278.rs
codegen/issue-101585-128bit-repeat.rs
codegen/issue-16602-1.rs
codegen/issue-16602-2.rs
codegen/issue-16602-3.rs
codegen/issue-27859.rs
codegen/issue-55976.rs
codegen/llvm-miscompile-metadata-invalidation-36023.rs
codegen/match-enum-range-metadata-misopt.rs
codegen/mono-respects-abi-alignment.rs
codegen/nested-enum-match-optimization-15793.rs
codegen/no-codegen-blowup-in-deeply-nested-struct.rs
codegen/output-slot-init-vs-noninit.rs
codegen/rvalue-mut-ref-box-drop.rs
codegen/shift-right-operand-mutation.rs
codegen/sret-aliasing-rules.rs
codegen/static-array-comparison-7012.rs
codegen/trait-objects-slice-coercion.rs
coroutine/addassign-yield.rs
coroutine/async_gen_fn_iter.rs
coroutine/borrow-in-tail-expr.rs
coroutine/discriminant.rs
coroutine/drop-track-addassign-yield.rs
coroutine/gen_fn_iter.rs
coroutine/issue-44197.rs
coroutine/issue-52398.rs
coroutine/issue-57084.rs
coroutine/issue-69039.rs
coroutine/issue-93161.rs
coroutine/iterator-count.rs
coroutine/live-upvar-across-yield.rs
coroutine/match-bindings.rs
coroutine/nested_coroutine.rs
coroutine/niche-in-coroutine.rs
coroutine/other-attribute-on-gen.rs
coroutine/overlap-locals.rs
coroutine/postfix-yield.rs
coroutine/reborrow-mut-upvar.rs
coroutine/resume-arg-size.rs
coroutine/resume-live-across-yield.rs
coroutine/static-coroutine.rs
coroutine/too-live-local-in-immovable-gen.rs
coroutine/uninhabited-field.rs
coroutine/yield-in-args-rev.rs
coroutine/yield-in-initializer.rs
coroutine/yield-subtype.rs
drop/box-conditional-drop-allocator.rs
drop/box-drop-unused-value-statement-regression.rs
drop/conditional-drop-10734.rs
drop/destructor-run-for-expression-4734.rs
drop/destructor-run-for-let-ignore-6892.rs
drop/drop-count-assertion-16151.rs
drop/drop-immediate-non-box-ty-9446.rs
drop/drop-in-for-loop-destructure.rs
drop/drop-noncopyable-raw-pointer.rs
drop/drop-on-empty-block-exit.rs
drop/drop-on-ret.rs
drop/drop-on-untaken-arm-raw-ptr.rs
drop/drop-on-untaken-arm.rs
drop/drop-order-comparisons-let-chains.rs
drop/drop-scope-exit.rs
drop/drop-trait-generic.rs
drop/drop-trait.rs
drop/drop-uninhabited-enum.rs
drop/drop-value-by-method.rs
drop/drop-with-trait-bound-calls-method-on-self.rs
drop/drop-with-type-ascription-1.rs
drop/drop-with-type-ascription-2.rs
drop/dropck-eyepatch-reorder.rs
drop/dropck-eyepatch.rs
drop/dropck_legal_cycles.rs
drop/dropflag-reinit-in-loop.rs
drop/dst-coerce-unsized-drop.rs
drop/enum-drop-impl-15063.rs
drop/for-expr-temporary-drop-scope.rs
drop/generic-drop-trait-bound-15858.rs
drop/if-let-guards-2.rs
drop/issue-21486.rs
drop/issue-23338-ensure-param-drop-order.rs
drop/issue-23611-enum-swap-in-drop.rs
drop/issue-2734.rs
drop/issue-2735-2.rs
drop/issue-2735-3.rs
drop/issue-2735.rs
drop/issue-30018-nopanic.rs
drop/issue-48962.rs
drop/issue-90752-raw-ptr-shenanigans.rs
drop/issue-90752.rs
drop/issue-979.rs
drop/multiple-drop-safe-code-25549.rs
drop/nested-return-drop-order.rs
drop/no-drop-flag-size.rs
drop/nondrop-cycle.rs
drop/or-pattern-drop-order.rs
drop/rc-trait-object-double-drop.rs
drop/same-alloca-reassigned-match-binding-16151.rs
drop/static-issue-17302.rs
drop/struct-field-drop-order.rs
drop/trait-object-drop-10802.rs
union/union-align.rs
union/union-backcomp.rs
union/union-const-codegen.rs
union/union-const-eval-field.rs
union/union-derive-rpass.rs
union/union-drop-assign.rs
union/union-drop.rs
union/union-inherent-method.rs
union/union-macro.rs
union/union-manuallydrop-rpass.rs
union/union-modification.rs
union/union-nodrop.rs
union/union-nonzero.rs
union/union-overwrite.rs
union/union-packed.rs
union/union-pat-refutability.rs
union/union-trait-impl.rs
union/union-transmute.rs
union/union_destructure.rs
abi/c-stack-returning-int64.rs
abi/numbers-arithmetic/return-float.rs
abi/relocation_model_pic.rs
abi/rust-tail-cc.rs:x64
associated-types/assoc-type-in-extern-fn-signature.rs
c-variadic/copy.rs
c-variadic/inherent-method.rs
c-variadic/roundtrip.rs
c-variadic/trait-method.rs
c-variadic/valid.rs
cfg/cfg-target-abi.rs
enum/enum-clike-ffi-as-int.rs
extern/empty-struct-extern-fn-16441.rs
extern/extern-compare-with-return-type.rs
extern/extern-types-manual-sync-send.rs
extern/extern-types-pointer-cast.rs
extern/extern-types-thin-pointer.rs
extern/extern-types-trait-impl.rs
extern/extern-wrong-value-type.rs
extern/issue-10025.rs
ffi/ffi-struct-size-alignment.rs
foreign/foreign-fn-with-more-than-8-byte-arg-size.rs
generics/generic-extern-mangle.rs
layout/aggregate-lang/struct-align.rs
layout/aggregate-lang/struct-offsets.rs
layout/aggregate-lang/struct-size.rs
layout/aggregate-lang/union-align.rs
layout/aggregate-lang/union-offsets.rs
layout/aggregate-lang/union-size.rs
layout/issue-112048-unsizing-field-order.rs
layout/issue-60431-unsized-tail-behind-projection.rs
layout/null-pointer-optimization.rs
layout/opt-repr-i32-min.rs
mir/mir_cast_fn_ret.rs
mir/mir_codegen_calls.rs
packed/dyn-trait.rs
packed/issue-118537-field-offset-ice.rs
packed/issue-118537-field-offset.rs
packed/issue-46152.rs
packed/misaligned-reference-drop-field-99838.rs
packed/packed-c-style-struct.rs
packed/packed-struct-address-of-element.rs
packed/packed-struct-generic-layout.rs
packed/packed-struct-generic-size.rs
packed/packed-struct-layout.rs
packed/packed-struct-match.rs
packed/packed-struct-optimized-enum.rs
packed/packed-struct-size.rs
packed/packed-struct-vec.rs
packed/packed-tuple-struct-layout.rs
packed/packed-tuple-struct-size.rs
repr/align-with-extern-c-fn.rs
repr/packed-struct-with-enum-53728.rs
rfcs/rfc-2396-target_feature-11/return-fn-ptr.rs
simd/intrinsic/inlining-issue67557-ice.rs
simd/issue-17170.rs
simd/issue-32947.rs
simd/libm_std_can_float.rs
simd/shuffle.rs:noopt
simd/shuffle.rs:opt
simd/size-align.rs
simd/type-generic-monomorphisation-extern-nonnull-ptr.rs
simd/type-generic-monomorphisation-power-of-two.rs
target-feature/target-feature-detection.rs
traits/object/extern-c-trait-object-methods.rs
unboxed-closures/unboxed-closures-abi.rs
uninhabited/uninhabited-transparent-return-abi.rs
""".split()

# Extra cases require one of two shared upstream files, or a revision.
AUXILIARY = """
macros/macros-in-extern.rs
asm/cfg.rs:reva
asm/cfg.rs:revb
asm/label-operand.rs:x86_64
abi/abi-sysv64-arg-passing.rs
abi/anon-extern-mod.rs
abi/c-stack-as-value.rs
abi/cabi-int-widening.rs
abi/extern/extern-call-deep.rs
abi/extern/extern-call-deep2.rs
abi/extern/extern-call-indirect.rs
abi/extern/extern-call-scrub.rs
abi/extern/extern-pass-FiveU16s.rs
abi/extern/extern-pass-TwoU16s.rs
abi/extern/extern-pass-TwoU32s.rs
abi/extern/extern-pass-TwoU64s.rs
abi/extern/extern-pass-TwoU8s.rs
abi/extern/extern-pass-char.rs
abi/extern/extern-pass-double.rs
abi/extern/extern-pass-empty.rs
abi/extern/extern-pass-u32.rs
abi/extern/extern-pass-u64.rs
abi/extern/extern-return-FiveU16s.rs
abi/extern/extern-return-TwoU16s.rs
abi/extern/extern-return-TwoU32s.rs
abi/extern/extern-return-TwoU64s.rs
abi/extern/extern-return-TwoU8s.rs
abi/foreign/foreign-fn-with-byval.rs
abi/issue-28676.rs
abi/issues/issue-62350-sysv-neg-reg-counts.rs
abi/issues/issue-97463-broken-abi-leaked-uninit-data.rs
abi/mir/mir_codegen_calls_variadic.rs
abi/numbers-arithmetic/i128-ffi.rs
abi/statics/static-mut-foreign.rs
abi/struct-enums/struct-return.rs
abi/union/union-c-interop.rs
abi/variadic-ffi.rs
simd/generics.rs
simd/intrinsic/float-math-pass.rs
simd/intrinsic/float-minmax-pass.rs
simd/intrinsic/generic-arithmetic-pass.rs
simd/intrinsic/generic-arithmetic-saturating-pass.rs
simd/intrinsic/generic-as.rs
simd/intrinsic/generic-bitmask-pass.rs
simd/intrinsic/generic-bswap-byte.rs
simd/intrinsic/generic-cast-pass.rs
simd/intrinsic/generic-cast-pointer-width.rs
simd/intrinsic/generic-comparison-pass.rs
simd/intrinsic/generic-elements-pass.rs
simd/intrinsic/generic-gather-scatter-pass.rs
simd/intrinsic/generic-reduction-pass.rs
simd/intrinsic/generic-select-pass.rs
simd/intrinsic/inlining-issue67557.rs
simd/intrinsic/ptr-cast.rs
simd/intrinsic/splat.rs
simd/issue-39720.rs
simd/issue-85915-simd-ptrs.rs
simd/issue-89193.rs
simd/masked-load-store.rs
simd/repr_packed.rs
simd/target-feature-mixup.rs
""".split()


# Some upstream run-pass files are module bodies without a main function.
# Compile them via their actual crate roots, keeping relative paths intact.
SIMPLE = "mod_dir_simple/test.rs"
MULTIFILE = "imports/issue-26873-multifile/issue-26873-multifile.rs"
MODULES = {
    MULTIFILE: ["mod.rs", "A/mod.rs", "A/B.rs", "A/C.rs"],
    "modules/mod_dir_implicit.rs": ["mod_dir_implicit_aux/mod.rs"],
    "modules/mod_dir_path.rs": [SIMPLE, "auxiliary/two_macros_2.rs"],
    "modules/mod_dir_path2.rs": [SIMPLE],
    "modules/mod_dir_path3.rs": [SIMPLE],
    "modules/mod_dir_path_multi.rs": [SIMPLE],
    "modules/mod_dir_recursive.rs": [SIMPLE, "mod_dir_simple/load_another_mod.rs"],
    "modules/mod_dir_simple.rs": [SIMPLE],
    "modules/mod_file.rs": ["mod_file_aux.rs"],
    "modules/mod_file_with_path_attr.rs": ["mod_file_aux.rs"],
    "non_modrs_mods/non_modrs_mods.rs": [
        "foors_mod.rs", "modrs_mod/mod.rs",
        "some_crazy_attr_mod_dir/arbitrary_name.rs",
        "some_crazy_attr_mod_dir/inner_modrs_mod/mod.rs",
        "some_crazy_attr_mod_dir/inner_modrs_mod/innest.rs",
        *(f"{parent}/{child}" for parent in ("foors_mod", "modrs_mod")
          for child in ("inline/somename.rs", "inner_modrs_mod/mod.rs",
                        "inner_modrs_mod/innest.rs", "inner_foors_mod.rs",
                        "inner_foors_mod/innest.rs")),
    ],
}


def module_files(name):
    return [f"ui/{Path(name).parent}/{child}" for child in MODULES.get(name, ())]


def read_cases(archive, cases, rust_aux=None):
    names = {"ui/" + case.partition(":")[0] for case in cases}
    for case in cases:
        names.update(module_files(case))
        if rust_aux and "files" in rust_aux:
            names.update(rust_aux["files"](case))
    if rust_aux and "stage" in rust_aux:
        names.add("auxiliary/rust_test_helpers.c")
    if any(case in AUXILIARY for case in cases):
        names.update(("auxiliary/minisimd.rs", "auxiliary/rust_test_helpers.c"))
    # Only the pinned runtime subset comes from outside tests/ui. Retain
    # the same project-relative keys for the helper and staging hooks.
    paths = {"ui/" + case: case for case in cases
             if rust_aux and case in rust_aux.get("MIR_RUNTIME", ())}
    members = extract_sources(archive, {paths.get(name, name) for name in names})
    return {name: members[paths.get(name, name)] for name in names}


def extract_sources(archive, names):
    with archive.open("rb") as stream, tempfile.TemporaryDirectory() as folder:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise RuntimeError("Rust source archive checksum mismatch")
        stream.seek(0)
        # GNU tar skips unrelated entries without indexing the 4 GiB tree.
        files = ["rustc-nightly-src/tests/" + name for name in sorted(names)]
        result = subprocess.run(["tar", "-xJf", "-", "--strip-components=2",
                                 "--no-recursion", "--occurrence=1", "--", *files],
                                cwd=folder, stdin=stream, capture_output=True)
        if result.returncode:
            raise RuntimeError("Cannot extract Rust fixtures")
        return {name: (Path(folder) / name).read_bytes() for name in names}


def panic_requirements(source):
    """Accept only the default panic status and literal stderr requirements."""
    if not re.search(rb"^//@[ \t]*run-fail$", source, re.M):
        return source, ()
    rule = rb"^//@[ \t]*error-pattern:[ \t]*(.*)$"
    patterns = tuple(re.findall(rule, source, re.M))
    if not patterns or not all(x.strip() for x in patterns):
        raise RuntimeError("Missing literal panic requirement")
    cleaned = re.sub(rule, b"", source, flags=re.M)
    return re.sub(rb"^//@[ \t]*run-fail$", b"//@ run-pass", cleaned, flags=re.M), patterns


def check_panic(status, stderr, patterns):
    if status != 101:
        raise RuntimeError(f"Expected panic exit code 101, got {status}")
    remaining = stderr
    for pattern in patterns:
        _, found, remaining = remaining.partition(pattern)
        if not found:
            raise RuntimeError("Missing or out-of-order panic diagnostic")


# A compile-flags line may combine several options. Match complete options
# and keep the original spelling, order and repetitions passed to rustc.
CODEGEN_OPTION = re.compile(
    r"-O|-g|-C[ \t]?(?:opt-level=[0-3sz]|debuginfo=[0-2]|codegen-units=[1-8]"
    r"|(?:debug[-_]assertions|overflow[-_]checks)(?:=yes|=no|=true|=false|=on|=off)?)"
    r"|-Z[ \t]?(?:mir-opt-level=[0-5]|validate-mir|lint-mir|inline[-_]mir=yes"
    r"|ub-checks=(?:yes|no)|fmt-debug=(?:shallow|full|none))"
)


def codegen_flags(setting):
    pos = 0
    while pos < len(setting):
        match = CODEGEN_OPTION.match(setting, pos)
        if not match or (match.end() < len(setting) and setting[match.end()] not in " \t"):
            return False
        pos = match.end()
        while pos < len(setting) and setting[pos] in " \t":
            pos += 1
    return bool(setting)


def options(source, revision, *, target_arch="x86_64"):
    directives = re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M)
    year = "2015"
    flags = []
    if "run-pass" not in directives:
        raise RuntimeError("Expected a run-pass test")
    for line in directives:
        if match := re.fullmatch(r"edition:\s*(2015|2018|2021|2024)", line):
            year = match[1]
        elif line.startswith("revisions: ") and revision in line.split()[1:]:
            flags.append("--cfg=" + revision)
        elif revision and (target := re.fullmatch(r"\[(\w+)\] only-(\w+)", line)):
            # rust-tail-cc uses x32/x64 labels, unlike the asm tests.
            arch = {"x32": "x86", "x64": "x86_64"}.get(target[1], target[1])
            if target[2] != arch or (revision == target[1] and arch != target_arch):
                raise RuntimeError("Wrong assembly test target")
        elif revision and line in {"[opt] compile-flags: -O", "[noopt] compile-flags: -Copt-level=0"}:
            if line.startswith(f"[{revision}]"):
                flags.append(line.split()[-1])
        elif line.startswith("compile-flags:"):
            setting = line.partition(":")[2].strip()
            if not codegen_flags(setting) and setting not in {
                "-Zcontract-checks=yes", "-C panic=abort", "-Cstrip=none", "-Znext-solver",
                "--cfg foo --check-cfg=cfg(foo)", "--cfg minisimd_const", "--cfg minisimd_const -O",
                "--check-cfg=cfg(target_has_reliable_f16b) -Copt-level=3",
                "--check-cfg=cfg(target_has_reliable_f16,target_has_reliable_f128)",
                "-C relocation-model=pic",
            }:
                raise RuntimeError("Unhandled compiletest directive")
            flags.extend(setting.split())
        elif line == "ignore-aarch64" and target_arch != "aarch64":
            continue
        elif line not in {
            "run-pass", f"only-{target_arch}", "only-linux", f"only-{target_arch}-unknown-linux-gnu",
            "needs-relocation-model-pic", "ignore-sgx no libc",
            "needs-asm-support", "needs-threads", "needs-subprocess", "needs-unwind",
            "ignore-backends: gcc", "ignore-android", "ignore-arm", "ignore-ohos does not use #[thread_local]",
            "ignore-32bit", "ignore-windows", "ignore-msvc", "ignore-emscripten",
        } and not line.startswith(("needs-unwind ", "ignore-i586 ", "ignore-emscripten ",
                                   "ignore-endian-big ", "ignore-fuchsia ", "reference: ")):
            raise RuntimeError("Unhandled compiletest directive")
    if revision and "--cfg=" + revision not in flags:
        raise RuntimeError("Missing test revision")
    return year, flags


def build_helpers(root, source, env):
    (root / "helper.c").write_bytes(source)
    for command in (["gcc", "-fPIC", "-c", "helper.c", "-o", "helper.o"],
                    ["gcc-ar", "rcs", "librust_test_helpers.a", "helper.o"]):
        result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError("Cannot build upstream C test helpers")


def normalize_thread_ids(stderr, *, escaped=False):
    # Keep thread identity, message, source location and ordering. Only OS
    # thread numbers in the default panic hook differ between executions.
    threads = {}

    def thread(match):
        index = threads.setdefault(match[2], len(threads))
        return match[1] + str(index).encode() + match[3]

    prefix = rb"(?<=\\n)" if escaped else rb"^"
    return re.sub(prefix + rb"(thread '[^'\r\n]*' \()([0-9]+)(\) panicked at )", thread, stderr, flags=re.M)


def simd_levels():
    # The upstream parent accepts SIGILL and prints a different line if
    # a child executes an unavailable ISA. A scalarized implementation may
    # succeed on that same CPU. Only invoke supported child modes when
    # the parent would call a target_feature function outside its contract.
    flags = [set(line.partition(":")[2].split())
             for line in Path("/proc/cpuinfo").read_text().splitlines()
             if line.partition(":")[0].strip() == "flags"]
    if not flags or "sse2" not in (available := set.intersection(*flags)):
        raise RuntimeError("missing x86-64 baseline CPU flags")
    levels = ["sse"]
    if "avx" in available:
        levels.append("avx")
        if {"avx512f", "avx512bw"} <= available:
            levels.append("avx512")
    return levels


def build_and_run(root, command, env, levels=None, *, fixture="", panic=(), test_args=None,
                  verify=None, messages=None, target_libdir=None):
    label = "nightly" if "rustle" not in command else "rustle"
    mode = ["test", "--no-run", "--bin", "ui_probe"] if test_args is not None else ["build"]
    # Only set the exact per-fixture variables used by compiletest. Keep
    # runtime-only variables out of the compiler and vice versa.
    build_env = env.copy()
    if fixture == "proc-macro/env.rs":
        build_env["THE_CONST"] = "1"
        build_env.pop("ANOTHER", None)
    elif fixture == "compiletest-self-test/rustc-env.rs":
        # Cargo build scripts set the two variables independently per crate.
        for key in ("PWD", "COMPILETEST_FOO", "COMPILETEST_BAR"):
            build_env.pop(key, None)
    elif fixture == "env-macro/simple.rs":
        build_env["FOO"] = "123abc"
    elif fixture == "env-macro/env-not-env.rs":
        build_env["MY_ENV"] = "/"
    elif fixture == "consts/const_in_pattern/issue-73431.rs":
        build_env.pop("RUSTC_LOG_COLOR", None)
    build = subprocess.run([*command, *mode, "--offline", "--locked", "--message-format=json"],
                           cwd=root, env=build_env, capture_output=True, timeout=180)
    if build.returncode:
        # Only print stable codes. Cargo diagnostics can contain local paths.
        codes = set()
        for line in build.stdout.splitlines():
            if not line.startswith(b"{"):
                continue
            event = json.loads(line)
            if event.get("reason") == "compiler-message":
                msg = event["message"]
                code = (msg.get("code") or {}).get("code", "")
                if msg.get("level") == "error" and re.fullmatch("E[0-9]{4}", code):
                    codes.add(code)
        # Keep linker and wrapper failures actionable without exposing argv,
        # source paths or diagnostics from user-controlled build scripts.
        diagnostic = (build.stderr + build.stdout).lower()
        for needle, tag in (
            (b"linking with", "link"),
            (b"version node not found", "version-node"),
            (b"no symbol version section", "symbol-version"),
            (b"undefined reference", "undefined"),
            (b"multiple definition", "duplicate"),
            (b"relocation truncated", "relocation"),
            (b"cannot find -l", "library"),
            (b"memcpy", "memcpy"),
            (b"memcmp", "memcmp"),
            (b"memmove", "memmove"),
            (b"memset", "memset"),
            (b"bcmp", "bcmp"),
            (b"_Unwind_Resume", "_Unwind_Resume"),
            (b"rust_eh_personality", "rust_eh_personality"),
            (b"__rust_no_alloc_shim_is_unstable", "__rust_no_alloc_shim_is_unstable"),
            (b"nftw", "nftw"),
            (b"GLIBC_2.2.5", "GLIBC_2.2.5"),
            (b"GLIBC_2.3.3", "GLIBC_2.3.3"),
            (b"__libc_start_main", "__libc_start_main"),
            (b"__stack_chk_fail", "__stack_chk_fail"),
            (b"nftw@", "nftw-version"),
            (b"exit@GLIBC", "exit-version"),
            (b"as: error", "assembler"),
            (b"assembler messages", "assembly"),
            (b"rust-lld", "lld"),
            (b"internal compiler error", "ice"),
            (b"panicked at", "panic"),
            (b"not supported", "unsupported"),
            (b"rustle: error", "wrapper"),
            (b"could not execute process", "spawn"),
            (b"failed to run custom build command", "build-script"),
        ):
            if needle.lower() in diagnostic:
                codes.add(tag)
        raise RuntimeError(f"{label} build failed ({build.returncode}, {sorted(codes)})")
    artifacts = [json.loads(line) for line in build.stdout.splitlines() if line.startswith(b"{")]
    libdirs = messages(fixture, artifacts, label) if messages else ()
    if verify is not None:
        # build-pass fixtures may diverge or invoke unresolved external
        # services if run. Only inspect the artifact, never launch it.
        verify(artifacts, label)
        return [], build.stderr
    exe, = [event["executable"] for event in artifacts if event.get("executable")]
    runs = []
    arguments = [(level,) for level in levels] if levels and len(levels) < 3 else [()]
    if test_args is not None:
        arguments = [test_args]
    run_env = dict(env, RUST_BACKTRACE="0")
    if libdirs:
        paths = list(map(str, libdirs))
        # Direct execution bypasses Cargo's runner. Rust dylibs can pull in
        # the target libstd even when the compiler loads its own host libstd.
        if target_libdir is not None:
            paths.append(str(target_libdir))
        if run_env.get("LD_LIBRARY_PATH"):
            paths.append(run_env["LD_LIBRARY_PATH"])
        run_env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
    if fixture in ("process/process-envs.rs", "process/process-remove-from-env.rs"):
        # These execute env. Keep unrelated CI variables out of the child.
        run_env = {k: v for k, v in run_env.items()
                   if k in ("PATH", "LD_LIBRARY_PATH", "LD_DEBUG", "LD_DEBUG_OUTPUT")}
    if fixture == "process/exec-env.rs":
        run_env["TEST_EXEC_ENV"] = "22"
    elif fixture == "threads-sendsync/spawning-with-debug.rs":
        run_env["RUST_LOG"] = "debug"
    elif fixture == "std/stdio-from.rs":
        work = root / f"{label}-stdio"
        work.mkdir()
        run_env["RUST_TEST_TMPDIR"] = str(work)
    no_runtime = fixture == "runtime/running-with-no-runtime.rs"
    if no_runtime:
        # Child 5 asserts that spawning a program named "test" fails.
        # Do not let the host's coreutils installation change this result.
        run_env["PATH"] = str(root / "empty-path")
    for args in arguments:
        # This test echoes argv[0]. Give it identical input despite the
        # separate build directories. Self-spawning tests need real paths.
        command_name = "ui_probe" if fixture == "match/match-string-slice.rs" else exe
        result = subprocess.run([command_name, *args], executable=exe, cwd=root, env=run_env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        if panic:
            check_panic(result.returncode, result.stderr, panic)
        elif result.returncode:
            raise RuntimeError(f"{label} run failed ({result.returncode})")
        if levels and not args and any(f"success with {level}".encode() not in result.stdout
                                       for level in levels):
            raise RuntimeError(f"{label} SIMD child failed on a supported CPU")
        if fixture == "match/match-string-slice.rs" and result.stdout != b"ui_probe\n":
            raise RuntimeError(f"{label} argv[0] was not preserved")
        if no_runtime and result.stdout:
            raise RuntimeError(f"{label} no-runtime subprocess failed")
        stderr = result.stderr
        if fixture == "command/command-current-dir.rs":
            # The parent prints the executable directory before relocating.
            folder = os.fsencode(Path(exe).resolve().parent)
            if stderr != b'cwd="' + folder + b'"\n':
                raise RuntimeError(f"{label} unexpected command working directory")
            stderr = b'cwd="$EXE_DIR"\n'
        elif fixture == "process/process-panic-after-fork.rs":
            # Keep the individual panic messages and exact child signal statuses.
            header, _, detail = stderr.partition(b"\n")
            if not re.fullmatch(rb"engaging allocator trap, parent pid=[1-9][0-9]*", header) or not detail:
                raise RuntimeError(f"{label} missing fork allocator trap")
            stderr = detail
        runs.append((result.stdout, normalize_thread_ids(stderr)))
    return runs, build.stderr


def valid_thread_output(name, stdout):
    lines = stdout.splitlines(keepends=True)
    if name == "std/park-timeout-wakeup-59020.rs":
        return Counter(lines) == Counter({b"Parking1\n": 100, b"Parking2\n": 100})
    if name == "threads-sendsync/yield1.rs":
        return sorted(lines) == [b"1\n", b"2\n"]
    if name == "threads-sendsync/unwind-resource.rs":
        parent = b"hiiiiiiiii\n"
        return (lines.count(parent) == 1 and [line for line in lines if line != parent]
                == [b"Hello!\n", b"About to send!\n", b"Sent!\n"])
    if name == "threads-sendsync/yield.rs":
        # Yield does not force the scheduler to switch threads.
        parent = [b"1\n", b"2\n", b"3\n"]
        child = [b"4\n", b"5\n", b"6\n"]
        return (len(lines) == 6 and [x for x in lines if x in parent] == parent
                and [x for x in lines if x in child] == child)
    if name == "threads-sendsync/task-comm-0.rs":
        sent = [b"sent 10\n", b"sent 20\n", b"sent 30\n"]
        received = [b"10\n", b"20\n", b"30\n"]
        return ([line for line in lines if line in sent] == sent
                and [line for line in lines if line in received] == received
                and len(lines) == 6 and lines.index(sent[0]) < lines.index(received[1])
                and lines.index(sent[1]) < lines.index(received[2]))
    if name == "threads-sendsync/comm.rs":
        # The sender logs before sending. Only its second line may float.
        return (lines[:1] == [b"sending\n"] and lines.count(b"value sent\n") == 1
                and [line for line in lines if line != b"value sent\n"] == [b"sending\n", b"received\n", b"10\n"])
    if name == "threads-sendsync/spawn-fn.rs":
        workers = [(b"hello from " + rank + b" spawned fn\n", f"{n}\n".encode())
                   for n, rank in enumerate((b"first", b"second", b"third"), 65)]
        required = [line for pair in workers for line in pair] + [b"parent sleeping\n"] * 30
        return (Counter(lines) == Counter(required)
                and all(lines.index(start) < lines.index(end) for start, end in workers))
    if name == "threads-sendsync/task-comm-3.rs":
        # 16 joined workers each send four messages. Preserve the main
        # thread's prefix, its verified sum and the workers' causal order.
        if (lines[:2] != [b"===== WITHOUT THREADS =====\n", b"Creating tasks\n"]
                or lines[-2:] != [b"Completed: Final number is: \n", b"480\n"]):
            return False
        start, send, end = b"Starting test00_start\n", b"Sending Message\n", b"Ending test00_start\n"
        counts = Counter()
        for line in lines[2:-2]:
            counts[line] += 1
            if not 4 * counts[end] <= counts[send] <= 4 * counts[start]:
                return False
        return counts == Counter({start: 16, send: 64, end: 16})
    if name == "threads-sendsync/task-comm-14.rs":
        # Two main-thread countdowns plus one print per child.
        countdown = [f"{i}\n".encode() for i in range(10, 0, -1)]
        remaining = iter(lines[:-1])
        return (lines[-1:] == [b"main thread exiting\n"]
                and Counter(lines[:-1]) == Counter(countdown * 3)
                and all(line in remaining for line in countdown * 2))
    raise ValueError("Unknown threaded fixture")


def valid_racing_hooks(stdout, stderr, source_path):
    # Ten joined waves each have ten panics at each of two sites. The hook
    # is process-wide, so any worker may see the default hook, either of
    # the printing hooks, or a silent hook installed by a different worker.
    lines = stdout.splitlines(keepends=True)
    if any(line not in {b"hello yes this is a\n", b"hello yes this is a part 2\n"} for line in lines):
        return False
    note = b"note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n"
    header = re.compile(rb"\nthread '<unnamed>' \((\d+)\) panicked at " + re.escape(source_path)
                        + rb":(24|34):5:\nexplicit panic\n")
    count = pos = 0
    waves = 1
    seen = Counter()
    while pos < len(stderr):
        match = header.match(stderr, pos)
        if not match or match[1] != str(count).encode():
            return False
        pos = match.end()
        if count == 0:
            if not stderr.startswith(note, pos):
                return False
            pos += len(note)
        # A site can only fire ten times before the next wave begins.
        if seen[match[2]] == 10:
            waves += 1
            seen.clear()
        seen[match[2]] += 1
        count += 1
    return waves <= 10 and count + len(lines) <= 200


def same_output(name, actual, expected, *, source_path=b"src/main.rs"):
    if name == "panics/panic-handler-flail-wildly.rs":
        return (len(actual) == len(expected) == 1
                and all(valid_racing_hooks(*run, source_path) for run in (actual[0], expected[0])))
    if name == "abi/stack-probes.rs":
        # The driver prints stderr from two separate child processes.
        # OS thread IDs in the SIGSEGV handler differ on every invocation.
        if len(actual) != 1 or len(expected) != 1 or actual[0][1] != expected[0][1]:
            return False
        outputs = []
        for stdout, _ in (actual[0], expected[0]):
            normalized, count = re.subn(
                rb"^(thread '[^'\r\n]*' \()[0-9]+(\) has overflowed its stack)$",
                rb"\1<tid>\2", stdout, flags=re.M)
            if count != 2:
                return False
            outputs.append(normalized)
        return outputs[0] == outputs[1]
    if name == "collections/hashmap/hashmap-debug-format.rs":
        # The fixture prints only when its first ordering check fails.
        reverse = b'Found {"two": 2, "one": 1}, but expected {"one": 1, "two": 2}\n'
        return (len(actual) == len(expected) == 1 and actual[0][1] == expected[0][1]
                and all(out in (b"", reverse) for out, _ in (actual[0], expected[0])))
    if name == "array-slice-vec/vec-index-bounds-check-overflow.rs":
        if len(actual) != 1 or len(expected) != 1:
            return False
        messages = []
        for stdout, stderr in (actual[0], expected[0]):
            match = re.fullmatch(rb"ov1 base = 0x([0-9a-f]{1,16})\nov1 idx = 0x([0-9a-f]{1,16})\n"
                                 rb"ov1 sizeof::<usize>\(\) = 0x8\nov1 idx \* sizeof::<usize>\(\) = 0x\1\n", stdout)
            if not match:
                return False
            base, index = (int(x, 16) for x in match.groups())
            if base != index * 8 or index < 3:
                return False
            diagnostic = f"index out of bounds: the len is 3 but the index is {index}\n".encode()
            if stderr.count(diagnostic) != 1:
                return False
            messages.append(stderr.replace(diagnostic, b"<checked bounds failure>\n"))
        return messages[0] == messages[1]
    panic_sources = {
        "allocator/no_std-alloc-error-handler-default.rs": b"alloc/src/alloc.rs",
        "iterators/rangefrom-overflow-2crates.rs": b"core/src/iter/range.rs",
        "process/println-with-broken-pipe.rs": b"std/src/io/stdio.rs",
        "iterators/iter-filter-count-debug-check.rs": b"core/src/iter/adapters/filter.rs",
        "iterators/iter-sum-overflow-overflow-checks.rs": b"core/src/iter/traits/accum.rs",
        "iterators/rangefrom-overflow-debug.rs": b"core/src/iter/range.rs",
        "iterators/rangefrom-overflow-overflow-checks.rs": b"core/src/iter/range.rs",
        "numbers-arithmetic/int-abs-overflow.rs": b"core/src/num/mod.rs",
        "numbers-arithmetic/next-power-of-two-overflow-debug.rs": b"core/src/num/mod.rs",
        "collections/hashmap/hashmap-capacity-overflow.rs": b"hashbrown-0.17.1/src/raw.rs",
        "numbers-arithmetic/overflowing-neg-nonzero.rs": b"core/src/num/nonzero.rs",
        "io-checks/write-macro-error.rs": b"core/src/io/write.rs",
        "iterators/iter-step-overflow-debug.rs": b"core/src/iter/range.rs",
        "iterators/iter-sum-overflow-debug.rs": b"core/src/iter/traits/accum.rs",
        "std/linux-getrandom-fallback.rs": b"std/src/sys/random/linux.rs",
    }
    # The checked revision exercises several operations implemented across
    # different core modules. Keep every module, source coordinate and payload.
    if name == "std/overflow-check-ops.rs":
        location = rb"( panicked at )(?:[^\r\n]*/)?(core/src/[a-z0-9_/]+\.rs:[0-9]+:[0-9]+:)"

        def core_paths(runs):
            return [(out, re.sub(location, rb"\1\2", err)) for out, err in runs]
        return core_paths(actual) == core_paths(expected)
    if name in panic_sources:
        # Preserve the expected module, line, column and entire panic payload.
        module = re.escape(panic_sources[name])
        pattern = rb"( panicked at )(?:[^\r\n]*/)?(" + module + rb":[0-9]+:[0-9]+:)"

        def normalize(runs):
            return [(out, re.sub(pattern, rb"\1\2", err)) for out, err in runs]
        return normalize(actual) == normalize(expected)
    if name == "panics/nested_panic_caught.rs":
        # A second panic forces a backtrace even with RUST_BACKTRACE=0.
        # Check both diagnostics, allowing only stack frames to vary.
        if len(actual) != 1 or len(expected) != 1 or actual[0][0] != expected[0][0]:
            return False
        messages = []
        for _, stderr in (actual[0], expected[0]):
            message, marker, trace = stderr.partition(b"\nstack backtrace:\n")
            if (not marker or message.count(b" panicked at ") != 2
                    or b"\nonce\n" not in message or not message.endswith(b"\ntwice")
                    or not re.fullmatch(rb"(?: *[0-9]+: +0x[0-9a-f]+ - [^\n]+\n(?: +at [^\n]+\n)*)+", trace)):
                return False
            messages.append(message)
        return messages[0] == messages[1]
    if name in ("binop/binops.rs", "cast/cast-region-to-uint.rs"):
        # The stack addresses vary independently across processes. Both
        # live values contain two isizes and cannot overlap.
        if len(actual) != 1 or len(expected) != 1 or actual[0][1] != expected[0][1]:
            return False
        for stdout, _ in (actual[0], expected[0]):
            if name == "cast/cast-region-to-uint.rs":
                pointer = re.fullmatch(rb"&x=([0-9a-f]{1,16})\n", stdout)
                if not pointer or not int(pointer[1], 16) or int(pointer[1], 16) % 8:
                    return False
                continue
            match = re.fullmatch(rb"q = ([0-9a-f]{1,16}), r = ([0-9a-f]{1,16})\n", stdout)
            if not match:
                return False
            q, r = (int(x, 16) for x in match.groups())
            if not q or not r or q % 8 or r % 8 or abs(q - r) < 16:
                return False
        return True
    if name == "runtime/rt-explody-panic-payloads.rs":
        # This fixture prints the child's Debug-formatted stderr to stdout.
        def child_log(runs):
            return [(normalize_thread_ids(out, escaped=True), err) for out, err in runs]
        return child_log(actual) == child_log(expected)
    if name in ("threads-sendsync/task-comm-0.rs", "threads-sendsync/comm.rs", "threads-sendsync/spawn-fn.rs",
                "threads-sendsync/task-comm-3.rs", "threads-sendsync/task-comm-14.rs",
                "threads-sendsync/unwind-resource.rs", "threads-sendsync/yield1.rs",
                "std/park-timeout-wakeup-59020.rs", "threads-sendsync/yield.rs"):
        return (len(actual) == len(expected) == 1 and actual[0][1] == expected[0][1]
                and all(valid_thread_output(name, stdout) for stdout, _ in (actual[0], expected[0])))
    return actual == expected


def check_trace(diagnostics):
    traces = [json.loads(line[8:]) for line in diagnostics.splitlines() if line.startswith(b"rustle: {")]
    if not traces or any(t["backend"] != "cranelift" or t["llvm"] or t["llvm_items"] for t in traces):
        raise RuntimeError("missing Cranelift codegen or unexpected LLVM")
    return traces


def libc_args(sysroot, target):
    # rustc-dev also installs compiler-only libc metadata on native hosts.
    libs = sysroot / "lib/rustlib" / target / "lib"
    candidates = list(libs.glob("liblibc-*.rlib"))
    if len(candidates) != 1:
        raise RuntimeError("Expected one target libc rlib")
    metadata = candidates[0].with_suffix(".rmeta")
    return ["--extern=libc=" + str(path) for path in [*candidates, metadata] if path.is_file()]


def compare(case, sources, host, product, stock=None, rust_aux=None):
    name, _, revision = case.partition(":")
    source = sources["ui/" + name]
    if rust_aux and "options" in rust_aux:
        if name in rust_aux.get("MIR_RUNTIME", ()):
            year, flags = rust_aux["runtime_options"](name, source, revision)
        elif name in rust_aux.get("MIXED", ()):
            year, flags = rust_aux["options"](source, revision, name)
        else:
            year, flags = rust_aux["options"](source, revision)
        panic = ()
    else:
        directives = rust_aux["driver"](name, source) if rust_aux else source
        directives, panic = panic_requirements(directives)
        if revision and rust_aux and name in rust_aux.get("REVISED", ()):
            year, flags = rust_aux["MATRIX"](directives)[revision]
        else:
            year, flags = options(directives, revision)
    libtest = rust_aux and "arguments" in rust_aux
    test_args = None
    if libtest:
        flags.extend(rust_aux["compile_flags"](source))
        test_args = rust_aux["arguments"](name)
    simd = case in AUXILIARY and name.startswith("simd/")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        # Preserve the test tree for relative #[path] references to minisimd.
        main = "ui/" + name if simd or panic or rust_aux or name in MODULES else "src/main.rs"
        # The issue-26873 driver refers to its sibling tree by directory
        # name. Place the driver one level above it without editing the source.
        if name == MULTIFILE:
            main = "ui/imports/issue-26873-multifile.rs"
        (root / main).parent.mkdir(parents=True)
        (root / main).write_bytes(source)
        for member in module_files(name):
            (root / member).parent.mkdir(parents=True, exist_ok=True)
            (root / member).write_bytes(sources[member])
        if simd:
            (root / "auxiliary").mkdir()
            (root / "auxiliary/minisimd.rs").write_bytes(sources["auxiliary/minisimd.rs"])
        # The async closure test asserts the full type name, including the
        # crate name assigned by compiletest from the original file stem.
        binary = "ui_probe"
        if name == "proc-macro/env.rs":
            binary = "foo"
        if name == "attributes/crate-name-attr-validation.rs":
            binary = "crate_name_attr_used"
        if name == "type/issue-94187-verbose-type-name.rs":
            binary = Path(name).stem.replace("-", "_")
        if name == "attributes/z-crate-attr/respect-existing-attrs.rs":
            binary = "override"  # Must match the fixture's explicit crate_name.
        if name in ("async-await/async-closures/type-name.rs", "typeck/type-name-intrinsic-usage-61894.rs",
                    "type/type-name-basic.rs", "const-generics/const-generic-type_name.rs",
                    "macros/module-path-in-nested-modules.rs", "backtrace/backtrace.rs",
                    "backtrace/std-backtrace.rs"):
            binary = Path(name).stem.replace("-", "_")
        library = rust_aux and name in rust_aux.get("LIBRARIES", ())
        target_header = "[lib]" if library else "[[bin]]"
        if rust_aux and name in rust_aux.get("CONSUMERS", ()):
            main = "consumer.rs"
        (root / "Cargo.toml").write_text(
            f'[package]\nname="ui_probe"\nversion="0.1.0"\nedition="{year}"\n[workspace]\n'
            f'{target_header}\nname="{binary}"\npath="{main}"\n')
        (root / "Cargo.lock").write_text(
            'version = 4\n\n[[package]]\nname = "ui_probe"\nversion = "0.1.0"\n')
        if rust_aux and "stage" in rust_aux:
            rust_aux["stage"](root, name, sources)
        control = {key: val for key, val in os.environ.items()
                   if not key.startswith(("RUSTC", "RUSTDOC", "RUSTLE_", "CARGO_BUILD_",
                                          "CARGO_PROFILE_", "CARGO_ENCODED_"))
                   and key not in ("CARGO", "RUSTFLAGS", "RUSTUP_TOOLCHAIN",
                                   "LD_DEBUG", "LD_DEBUG_OUTPUT", "LD_LIBRARY_PATH")}
        control.update(CARGO_TARGET_DIR=str(root / "control"), CARGO_INCREMENTAL="0",
                       CARGO_PROFILE_DEV_DEBUG="0")
        logs = root / "logs"
        logs.mkdir()
        command = ["cargo", AUDIT["NIGHTLY"]]
        if stock:
            target = "x86_64-unknown-linux-gnu"
            command = [stock / "bin/cargo"]
            control = dict(PATH=f"{stock}/bin:/usr/bin:/bin", HOME=str(root),
                           CARGO_HOME=str(root / "nightly-home"), LC_ALL="C",
                           RUSTC=str(stock / "bin/rustc"), CARGO_TARGET_DIR=str(root / "control"),
                           CARGO_INCREMENTAL="0", CARGO_PROFILE_DEV_DEBUG="0",
                           LD_LIBRARY_PATH=f"{stock}/lib:{stock}/lib/rustlib/{target}/lib")
            # Exercise the installed cargo-rustle command, including its
            # own backend selection. Do not inherit the bootstrap wrapper.
            env = dict(PATH=f"{host}/bin:/usr/bin:/bin", HOME=str(root),
                       CARGO_HOME=str(root / "ohm-home"), LC_ALL="C", RUSTC_BOOTSTRAP="1",
                       RUSTLE_TRACE="1", CARGO_PROFILE_DEV_DEBUG="0",
                       LD_LIBRARY_PATH=f"{host}/lib:{host}/lib/rustlib/{target}/lib")
        else:
            env = environment(host, product, False)
        env.update(CARGO_INCREMENTAL="0", LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"))
        if (name == "abi/stack-probes.rs"
                or (rust_aux and name in rust_aux.get("NATIVE", ()))
                or (case in AUXILIARY and name.startswith(("abi/", "macros/")))
                or (rust_aux and "stage" in rust_aux and (name.startswith("abi/") or name == "proc-macro/macros-in-extern.rs"))):
            build_helpers(root, sources["auxiliary/rust_test_helpers.c"], env)
            flags.append("-Lnative=.")
        target_libdir = None
        if not stock and rust_aux and name in rust_aux.get("DYLIBS", ()):
            target_libdir = product / "sysroot/lib/rustlib/x86_64-unknown-linux-gnu/lib"
            control["LD_LIBRARY_PATH"] = subprocess.check_output(
                ["rustc", AUDIT["NIGHTLY"], "--print", "target-libdir"],
                env=control, text=True, timeout=30).strip()
        if flags:
            control["RUSTFLAGS"] = env["RUSTFLAGS"] = " ".join(flags)
        control["RUSTFLAGS"] = " ".join([*flags, "-Zcodegen-backend=llvm"])
        # sigpipe-utils imports rustc_private libc from the helper crate.
        if b"extern crate libc" in source or name in {
            "runtime/on-broken-pipe/child-processes.rs",
            "runtime/on-broken-pipe/error.rs", "runtime/on-broken-pipe/kill.rs",
            "runtime/on-broken-pipe/not-used.rs",
        }:
            # rustc-dev also installs metadata for the compiler's own libc.
            # Pin each run to the library shipped with that target's std.
            for current, sysroot in ((control, stock), (env, host if stock else product / "sysroot")):
                if sysroot is None:
                    sysroot = Path(subprocess.check_output(
                        ["rustc", AUDIT["NIGHTLY"], "--print", "sysroot"], text=True,
                        env=current, timeout=30).strip())
                extra = libc_args(sysroot, "x86_64-unknown-linux-gnu")
                current["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(
                    [*current.pop("RUSTFLAGS", "").split(), *extra])
        levels = simd_levels() if name == "simd/target-feature-mixup.rs" else None
        if levels:
            print(json.dumps(dict(simd_levels=levels, unsupported_cpu_levels=[
                x for x in ("avx", "avx512") if x not in levels])), flush=True)
        messages = rust_aux.get("messages") if rust_aux else None
        verify = rust_aux.get("verify") if rust_aux else None
        if library:
            verify = rust_aux["verify_library"]
        bin_builder = rust_aux and rust_aux.get("AUX", {}).get("build_bins")
        if bin_builder:
            bin_builder(root, name, sources, command, control, build_and_run, check_trace)
        expected, _ = build_and_run(root, command, control, levels, fixture=name, panic=panic,
                                    test_args=test_args, verify=verify, messages=messages)
        candidate = [host / "bin/cargo", "rustle"]
        if bin_builder:
            bin_builder(root, name, sources, candidate, env, build_and_run, check_trace)
        actual, diagnostics = build_and_run(root, candidate, env, levels,
                                            fixture=name, panic=panic, test_args=test_args,
                                            verify=verify, messages=messages, target_libdir=target_libdir)
        if libtest:
            for run in (actual, expected):
                stdout, stderr = run[0]
                run[0] = (rust_aux["output"](name, sources, stdout), stderr)
        if rust_aux and "check" in rust_aux:
            rust_aux["check"](name, sources, expected, "nightly")
            rust_aux["check"](name, sources, actual, "rustle")
        if rust_aux and "check_revision" in rust_aux:
            rust_aux["check_revision"](name, revision, sources, expected, "nightly")
            rust_aux["check_revision"](name, revision, sources, actual, "rustle")
        AUDIT["audit_loader"](logs, True)
        traces = check_trace(diagnostics)
        if not same_output(name, actual, expected):
            raise RuntimeError("stdout or stderr differs from nightly")
        return sum(t["rattle_functions"] for t in traces)



def discover(archive, panics=False, *, target_arch="x86_64"):
    """Select standalone binaries with supported compiletest directives."""
    mode = b"run-fail" if panics else b"run-pass"
    selector = re.compile(rb"^//@[ \t]*" + mode + rb"[ \t]*\r?$", re.M)
    known = {name.partition(":")[0] for name in [*CASES, *MODULES, *AUXILIARY]}
    children = {member.removeprefix("ui/") for name in MODULES for member in module_files(name)}
    # These leftover support files in the pinned tree carry run-pass
    # directives but have no driver. Even foreign.rs defines a main that
    # requires the removed rustrt and libc bindings. Imported mains in
    # genuine standalone tests must remain eligible.
    orphans = {
        "foreign/foreign-src/foreign.rs",
        "foreign/foreign-mod-src/inner.rs",
        "modules/module-polymorphism3-files/float-template/inst_f32.rs",
        "modules/module-polymorphism3-files/float-template/inst_f64.rs",
        "modules/module-polymorphism3-files/float-template/inst_float.rs",
    }
    counts = Counter()
    files = {}
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise RuntimeError("Rust source archive checksum mismatch")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|xz") as source:
            for member in source:
                prefix = "rustc-nightly-src/tests/ui/"
                if not member.isfile() or not member.name.startswith(prefix) or not member.name.endswith(".rs"):
                    continue
                name = member.name[len(prefix):]
                body = source.extractfile(member).read()
                if not selector.search(body):
                    continue
                if name in children or name in orphans:
                    counts["support_module"] += 1
                    continue
                if name in known:
                    counts["curated"] += 1
                    continue
                try:
                    options(panic_requirements(body)[0] if panics else body, "", target_arch=target_arch)
                except (RuntimeError, UnicodeError):
                    counts["directive_or_encoding"] += 1
                    continue
                if (not re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
                        or "auxiliary" in Path(name).parts or ".." in Path(name).parts
                        or re.search(rb"\bmod\s+\w+\s*;|\binclude(?:_str|_bytes)?\s*!|#!\s*\[crate_(name|type)", body)):
                    counts["external_source_or_crate_settings"] += 1
                    continue
                if "ui/" + name in files:
                    raise RuntimeError("Duplicate Rust test entry")
                files["ui/" + name] = body
    if not files:
        raise RuntimeError("No additional standalone Rust cases")
    print(json.dumps(dict(discovered=len(files), outside_selection=counts)), flush=True)
    return files


def check_one(case, sources, host, product, stock, rust_aux=None):
    try:
        return compare(case, sources, host, product, stock, rust_aux), None
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return 0, str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__


def main():
    rust_aux = None
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="2026-11-13 rustc-nightly-src.tar.xz")
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--auxiliary", action="store_true",
                        help="also run C ABI, minisimd and assembly revision tests")
    parser.add_argument("--ohm", type=Path, help="installed Ohm driver with cargo-rustle")
    parser.add_argument("--control-host", type=Path, help="pinned LLVM nightly for --ohm")
    parser.add_argument("--panics", action="store_true", help="compare run-fail cases with literal panic messages")
    parser.add_argument("--additional", action="store_true",
                        help="run additional standalone upstream cases outside the curated suite")
    parser.add_argument("--check-run-results", action="store_true",
                        help="compare both compilers with pinned stdout and stderr")
    parser.add_argument("--libtest", action="store_true",
                        help="run upstream --test crates including custom runners and listing checks")
    parser.add_argument("--rust-auxiliary", action="store_true",
                        help="run the separate Rust path dependency and proc-macro suite")
    parser.add_argument("--revisions", action="store_true",
                        help="run complete selected compiletest revision and edition matrices")
    parser.add_argument("--compiler-options", action="store_true",
                        help="run pinned native UI cases with additional compiler flags")
    parser.add_argument("--elf", action="store_true",
                        help="run Linux x86_64 ABI, tail-call, linker and unwinding tests")
    parser.add_argument("--build-pass", action="store_true",
                        help="verify fresh linked binaries without running build-pass fixtures")
    opts = parser.parse_args()
    suites = {"aux": opts.rust_auxiliary, "libtest": opts.libtest,
              "results": opts.check_run_results, "revisions": opts.revisions, "build": opts.build_pass,
              "elf": opts.elf, "options": opts.compiler_options}
    if sum((opts.additional, opts.panics, opts.auxiliary)) > 1:
        parser.error("Choose one upstream comparison suite")
    if any(suites.values()):
        if opts.additional or opts.panics or opts.auxiliary or sum(suites.values()) != 1:
            parser.error("Select one Rust UI suite")
        module = next(name for name, active in suites.items() if active)
        rust_aux = runpy.run_path(str(ROOT / "tools" / f"rust-ui-{module}.py"))
        if opts.build_pass and not callable(rust_aux.get("verify")):
            parser.error("Missing build-pass artifact verifier")
    if bool(opts.ohm) != bool(opts.control_host):
        parser.error("--ohm and --control-host must be used together")
    host = (opts.ohm or opts.host).resolve()
    stock = None
    if opts.ohm:
        stock = opts.control_host.resolve()
        probe = runpy.run_path(str(ROOT / "tools/bench-ohm-host.py"))["host"]
        with tempfile.TemporaryDirectory() as folder:
            probe(host, host / "lib/rustle/librustc_codegen_rustle.so", Path(folder))
            probe(stock, None, Path(folder))
    cases = CASES + list(MODULES) + (AUXILIARY if opts.auxiliary else [])
    if rust_aux:
        cases = list(rust_aux["CASES"])
    try:
        if opts.additional or opts.panics:
            sources = discover(opts.archive, opts.panics)
            cases = sorted(name.removeprefix("ui/") for name in sources)
        else:
            sources = read_cases(opts.archive, cases, rust_aux)
            if opts.revisions or opts.libtest:
                cases = rust_aux["expand"](sources)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except OSError:
        raise SystemExit("Cannot read the source archive or run GNU tar") from None
    passed = quick = 0
    with ThreadPoolExecutor(max_workers=2 if opts.additional else 1) as pool:
        product = opts.portable.resolve()
        results = pool.map(lambda case: check_one(case, sources, host, product, stock, rust_aux), cases)
        for name, (count, reason) in zip(cases, results, strict=True):
            if reason is not None:
                print(f"FAILED {name}: {reason}", flush=True)
            else:
                quick += count
                passed += 1
                print(f"ok {name}", flush=True)
    suite = "rust-ui-additional" if opts.additional else "rust-ui-run-pass"
    if opts.panics:
        suite = "rust-ui-panics"
    if opts.build_pass:
        suite = "rust-ui-build-pass"
    elif opts.compiler_options:
        suite = "rust-ui-options"
    elif opts.elf:
        suite = "rust-ui-elf"
    elif opts.revisions:
        suite = "rust-ui-revisions"
    elif opts.check_run_results:
        suite = "rust-ui-results"
    elif rust_aux:
        suite = "rust-ui-libtest" if opts.libtest else "rust-ui-auxiliary"
    print(json.dumps(dict(suite=suite, cases=len(cases), passed=passed,
                          compiler="ohm" if stock else "portable",
                          failed=len(cases) - passed, quick_functions=quick)))
    if passed != len(cases):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
