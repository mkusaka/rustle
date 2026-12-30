"""Verify linked upstream build-pass fixtures without executing their code."""
import os
from pathlib import Path
import re
import struct
import subprocess

CASES = """
abi/extern-c-two-doubles-x86_64-5754.rs
abi/large-byval-align.rs
abi/extern/extern-c-method-return-struct.rs
abi/return-ref-as-immediate-in-codegen.rs
array-slice-vec/large-zst-array-compilation-time-68010.rs
asm/asm-const-ptr-mir-inline.rs
asm/asm-with-nested-closure.rs
asm/generic-const.rs
asm/global-asm-mono-sym-fn.rs
asm/global-asm-with-lifetimes.rs
asm/naked-functions/mono-sym-fn.rs
associated-consts/traits-associated-consts-ice-56870.rs
associated-type-bounds/resolution-failure-building-vtable-representation-ice-90691.rs
associated-types/assoc-type-in-strategy-pattern-iterator.rs
associated-types/assoc-type-projection-on-ref-lifetime.rs
associated-types/issue-64848.rs
associated-types/normalization-debruijn-1.rs
associated-types/normalization-debruijn-2.rs
associated-types/normalization-debruijn-3.rs
assumptions_on_binders/object-candidate-regions-issue-157729.rs
async-await/async-closure-matches-expr.rs
async-await/async-closures/dyn-coercion-asyncfn-issue-160355.rs
async-await/async-closures/implements-fnmut.rs
async-await/async-closures/signature-deduction.rs
async-await/async-drop/assign-incompatible-types.rs
async-await/await-sequence.rs
async-await/default-struct-update.rs
async-await/drop-and-assign.rs
async-await/field-assign.rs
async-await/issue-61793.rs
async-await/issue-62658.rs
async-await/issue-93648.rs
async-await/issues/issue-66695-static-refs.rs
async-await/issues/issue-67611-static-mut-refs.rs
async-await/non-trivial-drop.rs
attributes/unsafe/cfg-unsafe-attributes.rs
attributes/unsafe/unsafe-attributes.rs
binding/ref-in-let-lhs-in-field.rs
borrowck/borrowed-pointer-in-struct-5884.rs
box/large-allocator-ice.rs
c-variadic/variadic-ffi-no-fixed-args.rs
cast/raw-pointer-from-str-comparison.rs
closures/deeply-nested_closures.rs
codegen/codegen-binder-not-ignored-in-generic-fn.rs
codegen/issue-64401.rs
codegen/issue-99551.rs
codegen/no-divide-by-zero-in-llvm-type.rs
codegen/ref-dyn-trait-in-structs-and-enums.rs
codegen/sub-principals-in-codegen.rs
coercion/codegen-smart-pointer-with-alias.rs
coercion/coerce-reborrow-multi-arg.rs
coercion/fudge-inference/fudge-eager-resolve-breakage-2.rs
const-generics/const_trait_fn-issue-88433.rs
const-generics/expose-default-substs-param-env.rs
const-generics/generic_const_exprs/eval-try-unify.rs
const-generics/generic_const_exprs/issue-100217.rs
const-generics/generic_const_exprs/issue-73298.rs
const-generics/generic_const_exprs/issue-82268.rs
const-generics/generic_const_exprs/issue-83972.rs
const-generics/generic_const_exprs/issue-84669.rs
const-generics/generic_const_exprs/issue-86710.rs
const-generics/issue-70408.rs
const-generics/issues/issue-61336-1.rs
const-generics/issues/issue-70180-1-stalled_on.rs
const-generics/issues/issue-70180-2-stalled_on.rs
const-generics/issues/issue-83288.rs
const-generics/issues/issue-87076.rs
const-generics/issues/issue-87470.rs
const-generics/issues/issue-87964.rs
const-generics/issues/issue-89146.rs
const-generics/issues/issue-89320.rs
const-generics/issues/issue-89334.rs
const-generics/issues/issue-97634.rs
const-generics/occurs-check/bind-param.rs
const_prop/unreachable-bounds.rs
const_prop/unreachable-overflow.rs
const_prop/unsized-local-ice.rs
consts/closure-in-foreign-crate.rs
consts/const-array-oob-in-range-expr.rs
consts/const-eval/issue-100878.rs
consts/const-eval/issue-84957-const-str-as-bytes.rs
consts/const-fn-zst-args.rs
consts/control-flow/dead_branches_dont_eval.rs
consts/drop-maybe_uninit.rs
consts/enclosing-scope-rule.rs
consts/issue-21562.rs
consts/issue-69191-ice-on-uninhabited-enum-field.rs
consts/issue-69312.rs
consts/large-zst-array-77062.rs
coroutine/derived-drop-parent-expr.rs
coroutine/drop-control-flow.rs
coroutine/drop-tracking-yielding-in-match-guards.rs
coroutine/issue-57017.rs
coroutine/reinit-in-match-guard.rs
coroutine/static-mut-reference-across-yield.rs
coroutine/static-reference-across-yield.rs
coroutine/yielding-in-match-guards.rs
derives/six-hundred-fields.rs
drop/async-drop-cycle-issue-165263.rs
drop/issue-110682.rs
drop/issue-35546.rs
drop/static-variable-with-drop-trait-9243.rs
entry-point/hello-world.rs
extern/extern-c-method-with-str-param.rs
extern/extern-no-mangle.rs
extern/issue-10763.rs
extern/issue-1251.rs
float/f16-into-f32.rs
force-inlining/shims.rs
generic-associated-types/issue-81487.rs
generics/ssa-rval-monomorphization-issue-157922.rs
higher-ranked/trait-bounds/normalize-under-binder/issue-80706.rs
impl-trait/defined-by-trait-resolution.rs
impl-trait/projection.rs
inline-const/const-expr-array-init.rs
intrinsics/volatile-load-store-ice.rs
iterators/issue-58952-filter-type-length.rs
lifetimes/anonymize-unnamed-bound-vars-in-binders.rs
lifetimes/issue-36744-without-calls.rs
limits/limit-huge-struct-derive-debug.rs
linking/no-gc-encapsulation-symbols.rs
lint/clashing-extern-fn-issue-130851.rs
lint/dead-code/empty-unused-public-enum.rs
lint/dead-code/unused-variant-pub.rs
lint/ice-unions-known-panics-lint-issue-121534.rs
lint/issue-1866.rs
lint/unused_braces_macro.rs
loops/infinite-loop-simplify-cfg-75704.rs
macros/issue-78333.rs
mir/field-projection-invariant.rs
mir/field-ty-ascription-enums.rs
mir/field-ty-ascription.rs
mir/gvn-intern-ice-160750.rs
mir/issue-68841.rs
mir/issue-73914.rs
mir/issue-75419-validation-impl-trait.rs
mir/issue-76248.rs
mir/issue-77911.rs
mir/issue-80949.rs
mir/issue66339.rs
mir/thir-constparam-temp.rs
mir/unsize-trait.rs
never_type/basic/never-type-in-nested-fn-decl.rs
offset-of/offset-of-temporaries.rs
offset-of/offset-of-unsized.rs
parallel-rustc/export-symbols-deadlock-issue-118205.rs
parser/accept-lifetime-list-empty-or-trailing-comma.rs
parser/float-literals.rs
recursion/issue-86784.rs
resolve/enum-variant-import-2904.rs
resolve/struct-function-same-name-2487.rs
rfcs/rfc-3391-result-ffi-guarantees.rs
simd/wasm-simd-indirect.rs
span/span-extend-prev-while-multibyte.rs
static/issue-34194.rs
static/static-array-shared-slice-references.rs
static/static-str-deref-ref.rs
statics/enum-with-static-str-variant-13214.rs
statics/issue-15261.rs
statics/nested-allocations-dont-inherit-codegen-attrs.rs
statics/static-mut-unsafe-init.rs
statics/static-mut-with-assoc-type-field.rs
symbol-names/issue-53912.rs
target-feature/asm-implied-features-issue-128125.rs
target-feature/implied-features.rs
trait-bounds/issue-95640.rs
trait-bounds/uncallable-fn-with-unimplemented-bound.rs
traits/issue-103563.rs
traits/issue-104322.rs
traits/issue-56202.rs
traits/object/inherent-method-on-dyn-with-rc-coercion.rs
traits/operator-overloading-issue-52025.rs
traits/trait-upcasting/mono-impossible.rs
type-alias-impl-trait/assoc-projection-ice.rs
type-alias-impl-trait/cross_inference_pattern_bug.rs
type-alias-impl-trait/destructure_tait-layout_of-ice-113594.rs
type-alias-impl-trait/issue-65918.rs
type-alias-impl-trait/wf-check-fn-ptrs.rs
typeck/issue-88609.rs
union/union-field-access-error-65462.rs
unsafe/maybe-uninit-zero-sized-types.rs
unsized/issue-23649-3.rs
unwind-abis/ffi-unwind-calls-lint.rs
variance/covariant_unsafe_cell_is_covariant.rs
""".split()


# Only select upstream libraries that produce nonempty code sections.
LIBRARIES = """
asm/naked-functions/target-feature.rs
async-await/async-drop/async-drop-async-gen-return-pending.rs
async-await/async-drop/async-drop-future-drop-poll.rs
closures/capture-unsized-by-ref.rs
const_prop/ice-issue-111353.rs
consts/empty-array-index-in-struct-init.rs
lto/lto-weak-merge-functions.rs
mir/issue-109743.rs
mir/mir_codegen_ssa.rs
mir/ssa-analysis-regression-50041.rs
mir/ssa_call_ret.rs
never_type/diverging-inline-asm-input-place-copy.rs
""".split()
CASES.extend(LIBRARIES)


def options(source, revision):
    lines = re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M)
    if revision or lines.count("build-pass") != 1:
        raise RuntimeError("Expected one standalone build-pass directive")
    year = None
    flags = []
    for line in lines:
        if year is None and (match := re.fullmatch(r"edition:\s*(2015|2018|2021|2024)", line)):
            year = match[1]
        elif line.startswith("compile-flags:") and not flags and (
                setting := line.partition(":")[2].strip()) in {
            "-Copt-level=0", "-Znext-solver", "-Zmir-enable-passes=+GVN",
            "-Zassumptions-on-binders -Znext-solver=globally",
            "-Zmir-opt-level=2", "-Zmir-opt-level=3", "-Z mir-opt-level=3", "-Z mir-opt-level=4",
        }:
            flags.extend(setting.split())
        elif line not in {
            "build-pass", "compile-flags: --crate-type=lib", "needs-unwind", "needs-asm-support", "needs-threads", "only-x86_64",
            "only-x86_64-unknown-linux-gnu", "only-linux", "ignore-backends: gcc", "no-prefer-dynamic",
        }:
            raise RuntimeError("Unhandled build-pass directive")
    return year or "2015", flags


def linked(path):
    """Require ELF64 x86-64 machine code at the program's entry point."""
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        header = stream.read(64)
        if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
            return False
        kind, machine, version, entry, offset = struct.unpack_from("<HHIQQ", header, 16)
        width, count = struct.unpack_from("<HH", header, 54)
        if (kind not in (2, 3) or machine != 62 or version != 1 or not entry or width != 56
                or offset < 64 or offset + count * width > size):
            return False
        stream.seek(offset)
        for _ in range(count):
            segment, flags, start, address, _, length, memory, _ = struct.unpack("<II6Q", stream.read(width))
            if (segment == 1 and flags & 1 and address <= entry < address + length
                    and length <= memory and start + length <= size):
                return True
    return False


def verify(events, label):
    artifacts = [event for event in events if event.get("reason") == "compiler-artifact"
                 and event.get("executable")]
    if len(artifacts) == 1:
        event = artifacts[0]
        target = event.get("target", {})
        if (target.get("name") == "ui_probe" and target.get("kind") == ["bin"]
                and event.get("fresh") is False and linked(Path(event["executable"]))):
            return
    raise RuntimeError(f"{label} did not build a fresh x86-64 executable")


def verify_library(events, label):
    artifacts = [event for event in events if event.get("reason") == "compiler-artifact"
                 and event.get("target", {}).get("kind") == ["lib"]
                 and event["target"].get("name") == "ui_probe"
                 and event.get("fresh") is False]
    archives = [Path(f) for event in artifacts for f in event["filenames"] if f.endswith(".rlib")]
    if len(archives) != 1:
        raise RuntimeError(f"{label} did not build a fresh rlib")
    archive, = archives
    with archive.open("rb") as stream:
        if stream.read(8) != b"!<arch>\n":
            raise RuntimeError(f"{label} did not produce an archive")
    result = subprocess.run(["readelf", "-WhS", archive], env=dict(os.environ, LC_ALL="C"),
                            capture_output=True, timeout=30)
    if result.returncode == 0:
        for member in result.stdout.split(b"File: ")[1:]:
            # A metadata member can itself be ELF. Require native code in
            # an actual relocatable object within the archive.
            if (member.partition(b"\n")[0].endswith(b".o)")
                    and re.search(rb"Machine:\s+Advanced Micro Devices X86-64", member)
                    and re.search(rb"Type:\s+REL\b", member)):
                lengths = re.findall(rb"\]\s+\.text\S*\s+PROGBITS\s+\w+\s+\w+\s+(\w+)\s+\w+\s+AX", member)
                if any(int(size, 16) for size in lengths):
                    return
    raise RuntimeError(f"{label} rlib lacks executable x86-64 object code")
