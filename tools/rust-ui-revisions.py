"""Run complete upstream revision matrices and supported edition ranges."""
from pathlib import Path
import re
import runpy

CASES = """
async-await/async-await.rs
async-await/async-closure.rs
async-await/drop-order/drop-order-for-async-fn-parameters.rs
async-await/drop-order/drop-order-for-temporary-in-tail-return-expr.rs
async-await/drop-order/drop-order-when-cancelled.rs
proc-macro/attr-cfg.rs
runtime/on-broken-pipe/child-processes.rs
const-generics/const-argument-cross-crate.rs
rfcs/rfc-2497-if-let-chains/edition-gate-macro.rs
intrinsics/panic-uninitialized-zeroed.rs
lifetimes/tail-expr-lock-poisoning.rs
type/issue-94187-verbose-type-name.rs
any/try_as_dyn.rs
any/try_as_dyn_mut.rs
any/try_as_dyn_soundness_test1.rs
any/try_as_dyn_soundness_test2.rs
associated-consts/associated-const-range-match-patterns.rs
async-await/track-caller/panic-track-caller.rs
borrowck/issue-52967-edition-2018-needs-two-phase-borrows.rs
codegen/subtyping-impacts-selection-1.rs
codegen/subtyping-impacts-selection-2.rs
const-generics/core-types.rs
const-generics/transparent-maybeunit-array-wrapper.rs
const-generics/type-dependent/const-arg-in-const-arg.rs
consts/control-flow/drop-pass.rs
consts/issue-64059.rs
coroutine/conditional-drop.rs
coroutine/control-flow.rs
coroutine/drop-env.rs
coroutine/gen_block_iterate.rs
coroutine/non-static-is-unpin.rs
coroutine/smoke-resume-args.rs
drop/drop_order.rs
drop/dynamic-drop.rs
drop/if-let-guards.rs
drop/if-let-super-let.rs
drop/super-let-tail-expr-drop-order.rs
field_representing_types/offset.rs
field_representing_types/traits.rs
float/classify-runtime-const.rs
fmt/format-args-capture.rs
higher-ranked/leak-check/leak-check-in-selection-1.rs
impl-trait/call_method_ambiguous.rs
macros/macro-pat-pattern-followed-by-or.rs
methods/method-lookup-order.rs
mir/clone-canonicalization-miscompile-132353.rs
mir/mir_calls_to_shims.rs
mir/mir_match_guard_let_chains_drop_order.rs
moves/bycopy_untupled.rs
offset-of/offset-of-slice-normalized.rs
pattern/deref-patterns/bindings.rs
pattern/deref-patterns/branch.rs
pattern/inc-range-pat.rs
precondition-checks/cfg-ub-checks-default.rs
rfcs/rfc-2091-track-caller/call-chain.rs
rfcs/rfc-2091-track-caller/caller-location-intrinsic.rs
rfcs/rfc-2091-track-caller/const-caller-location.rs
rfcs/rfc-2091-track-caller/intrinsic-wrapper.rs
rfcs/rfc-2091-track-caller/mir-inlined-macro.rs
rfcs/rfc-2091-track-caller/pass.rs
rfcs/rfc-2091-track-caller/std-panic-locations.rs
rfcs/rfc-2091-track-caller/track-caller-attribute.rs
rfcs/rfc-2091-track-caller/tracked-fn-ptr-with-arg.rs
rfcs/rfc-2091-track-caller/tracked-fn-ptr.rs
rfcs/rfc-2294-if-let-guard/compare-drop-order.rs
rfcs/rfc-2294-if-let-guard/drop-order.rs
rfcs/rfc-2294-if-let-guard/scope.rs
self/conflicting_inner.rs
self/conflicting_inner2.rs
std/overflow-check-ops.rs
traits/const-traits/const-drop.rs
traits/dyn-any-prefer-vtable.rs
traits/generic-cow-inference-regression.rs
traits/index-trait-multiple-impls-15734.rs
traits/issue-24010.rs
traits/next-solver/alias-bound-preference.rs
traits/vtable/impossible-method.rs
traits/vtable/lack-of-implied-bounds-for-opaque-types-unsound.rs
transmute/transmute-array-to-scalar.rs
transmute/transmute-zst-generics.rs
""".split()
YEARS = ("2015", "2018", "2021", "2024")
FLAGS = {
    "-Zunstable-options -Zon-broken-pipe=error", "-Zunstable-options -Zon-broken-pipe=kill",
    "-Zunstable-options -Zon-broken-pipe=inherit",
    "-Z lint-mir -Z validate-mir",
    "-Zstrict-init-checks",
    "--check-cfg=cfg(target_has_reliable_f16,target_has_reliable_f128)",
    "-Zverbose-internals --verbose",
    "-Znext-solver", "-Zmir-opt-level=3", "-Zmir-opt-level=0", "-Zmir-opt-level=4",
    "-Z mir-opt-level=0", "-Zinline-mir=false", "-Zinline-mir=no", "-Z validate-mir",
    "-Z lint-mir", "-C opt-level=0",
    "-C opt-level=1", "-C opt-level=3", "-O", "-C overflow-checks=on -O",
    "-C overflow-checks=true", "-C overflow-checks=false",
    "-Cdebug-assertions=yes", "-Cdebug-assertions=no",
    "--check-cfg=cfg(inherent_mut,bar_for_foo,mutbar_for_foo)",
    "--check-cfg=cfg(valbar_for_et_foo,valbar_for_etmut_foo)",
}


# Keep expected output tied to the specific upstream revision, including
# revisions where an empty stream (absence of a .run.stdout file) is required.
AUX = runpy.run_path(str(Path(__file__).with_name("rust-ui-aux.py")))
ARRAY_ITER = "iterators/into-iter-on-arrays-lint.rs"
BOX_ITER = "iterators/into-iter-on-boxed-slices-lint.rs"
FLOAT_FALLBACK = "float/f32-into-f32.rs"
EXTERN_PATH = "rust-2018/extern-crate-idiomatic.rs"
SELF_PATH = "rust-2018/extern-crate-referenced-by-self-path.rs"
ENUM_DISCR = "enum/enum-disr-val-pretty.rs"
# Exercise the unchanged program. Rustfix and pretty-printer comparisons
# remain compiletest responsibilities. Cargo supplies the explicit extern
# for EXTERN_PATH using the checked dependency below.
EXTRA_DIRECTIVES = {
    ARRAY_ITER: ("run-rustfix", "rustfix-only-machine-applicable"),
    BOX_ITER: ("run-rustfix", "rustfix-only-machine-applicable"),
    FLOAT_FALLBACK: ("run-rustfix",),
    ENUM_DISCR: ("pp-exact",),
    EXTERN_PATH: ("run-rustfix", "compile-flags:--extern edition_lint_paths"),
    SELF_PATH: ("run-rustfix",),
}
HELPERS = {
    EXTERN_PATH: ["edition-lint-paths.rs"],
    SELF_PATH: ["edition-lint-paths.rs"],
    "supertrait-shadowing/unstable.rs": ["shadowed_stability.rs"],
    "proc-macro/attr-cfg.rs": ["proc:attr-cfg.rs"],
    "async-await/async-await.rs": ["arc_wake.rs"],
    "async-await/async-closure.rs": ["arc_wake.rs"],
    **{f"async-await/drop-order/{case}.rs": ["arc_wake.rs"] for case in (
        "drop-order-for-async-fn-parameters", "drop-order-for-temporary-in-tail-return-expr",
        "drop-order-when-cancelled",
    )},
    "runtime/on-broken-pipe/child-processes.rs": ["sigpipe_utils=sigpipe-utils.rs"],
    "const-generics/const-argument-cross-crate.rs": ["const_generic_lib.rs"],
    "rfcs/rfc-2497-if-let-chains/edition-gate-macro.rs": ["macro-in-2021.rs", "macro-in-2024.rs"],
    "async-await/async-closures/mut-ref-reborrow.rs": ["block-on.rs"],
    "async-await/async-closures/precise-captures.rs": ["block-on.rs"],
    "async-await/async-drop/dependency-dropped.rs": ["async-drop-dep.rs"],
    "coherence/dyn-trait-overlap/pr-review-132289-3.rs": ["pr_review_132289_3_lib.rs"],
}
STDOUT = {
    "async-await/async-closures/precise-captures.rs": ("call", "call_once", "force_once"),
    "async-await/async-drop/dependency-dropped.rs": ("with_feature", "without_feature"),
    "closures/2229_closure_analysis/preserve_field_drop_order2.rs": ("twenty_eighteen", "twenty_twentyone"),
    "coherence/dyn-trait-overlap/pr-review-132289-3.rs": ("old",),
    "editions/never-type-fallback.rs": ("e2021", "e2024"),
}
EMPTY = {
    "supertrait-shadowing/unstable.rs": ("off_normal", "off_shadowing", "on_shadowing"),
    "async-await/async-closures/mut-ref-reborrow.rs": ("e2021", "e2018"),
    "mir/hoist_deref_early_else.rs": ("noopt", "opt"),
}
# Pin every revision in mixed compile-fail/run-pass tests. The negative
# revisions belong to compiletest's diagnostic suite, never to this runner.
PATTERN = "pattern/rfc-3627-match-ergonomics-2024/experimental/"
OLD = ("stable2021", "classic2021", "structural2021")
NEW = ("classic2024", "structural2024")
SHUFFLE = "simd/monomorphize-shuffle-index.rs"
DROP_ORDER = "drop/drop-order-comparisons.rs"
MIXED = {
    DROP_ORDER: (("e2021", "e2024"), ()),
    ARRAY_ITER: (("@2015", "@2018"), ()),
    FLOAT_FALLBACK: (("old-solver", "next-solver"), ()),
    **{case: (("@2015",), ()) for case in (BOX_ITER, ENUM_DISCR, EXTERN_PATH, SELF_PATH)},
    PATTERN + "mut-ref-mut.rs": (OLD, NEW),
    PATTERN + "well-typed-edition-2024.rs": (NEW, OLD),
    PATTERN + "trait-selection-sanity.rs": (("with_impl",), ("without_impl",)),
    SHUFFLE: (("old", "generic_with_fn"), ("generic",)),
    "traits/const-traits/std-impl-gate.rs": (("gated",), ("stock",)),
    "traits/vtable/empty-supertrait-with-nonempty-supersupertrait.rs": (("run",), ("dump",)),
    "supertrait-shadowing/unstable.rs": (EMPTY["supertrait-shadowing/unstable.rs"], ("on_normal",)),
}
CASES.extend(name for name in MIXED if name not in EMPTY)
CASES.extend(STDOUT)
CASES.extend(EMPTY)


def filename(name, tag):
    return f"ui/{name.removesuffix('.rs')}.{tag}.run.stdout"


def files(case):
    name = case.partition(":")[0]
    if name == SHUFFLE:
        return ["auxiliary/minisimd.rs"]
    members = [filename(name, rev) for rev in STDOUT.get(name, ())]
    if name in HELPERS:
        members.extend(AUX["files"](name, HELPERS))
    members.extend(AUX["bin_files"](name))
    return members


def stage(root, name, sources):
    source = sources["ui/" + name]
    if name in HELPERS:
        AUX["stage"](root, name, sources, HELPERS)
    elif AUX["HELPER"].search(source):
        raise RuntimeError("Unexpected revision helper")
    if name == SHUFFLE:
        (root / "auxiliary").mkdir()
        (root / "auxiliary/minisimd.rs").write_bytes(sources["auxiliary/minisimd.rs"])
    checked = set()
    tags = matrix(source, name)
    for tag in re.findall(r"^//@[ \t]*(?:\[([\w-]+)\]\s*)?check-run-results$", source.decode(), re.M):
        checked.update((tag,) if tag else tags)
    if checked != set(STDOUT.get(name, EMPTY.get(name, ()))):
        raise RuntimeError("Unexpected checked revision list")


def messages(name, artifacts, compiler):
    lints = {
        ARRAY_ITER: ("array_into_iter", 4),
        BOX_ITER: ("boxed_slice_into_iter", 3),
        FLOAT_FALLBACK: ("float_literal_f32_fallback", 5),
    }
    if name not in lints:
        return
    code, expected = lints[name]
    count = sum(event.get("reason") == "compiler-message"
                and event["message"]["level"] == "warning"
                and (event["message"].get("code") or {}).get("code") == code
                for event in artifacts)
    if count != expected:
        raise RuntimeError(f"{compiler} expected {expected} {code} warnings, found {count}")


def check_revision(name, revision, sources, runs, compiler):
    if revision in STDOUT.get(name, ()):
        expected = sources[filename(name, revision)]
    elif revision in EMPTY.get(name, ()):
        expected = b""
    else:
        return
    if runs != [(expected, b"")]:
        raise RuntimeError(f"{compiler} output differs from the upstream revision fixture")


def editions(value):
    if value in YEARS:
        return (value,)
    # compiletest's range is half-open. Exercise each supported request,
    # without inventing a --cfg for an edition-only run.
    start, delim, stop = value.partition("..")
    if delim and start in YEARS and (not stop or stop in YEARS):
        allowed = YEARS[YEARS.index(start):YEARS.index(stop) if stop else len(YEARS)]
        if allowed:
            return allowed
    raise RuntimeError("Invalid compiletest edition range")


METHODS = ("inherent_mut", "bar_for_foo", "mutbar_for_foo", "valbar_for_et_foo", "valbar_for_etmut_foo")


def compile_flags(tag, value):
    if value in FLAGS:
        return value.split()
    # method-lookup-order encodes the five enabled cfgs in its revision.
    # Derive the exact list, including order, to reject unrelated --cfgs.
    if tag and re.fullmatch(r"b[01]{5}", tag):
        wanted = [arg for bit, name in enumerate(METHODS) if int(tag[1:], 2) & (1 << bit)
                  for arg in ("--cfg", name)]
        if wanted and wanted == value.split():
            return wanted
    raise RuntimeError("Unhandled compiletest revision flags")


def matrix(source, name=""):
    lines = re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M)
    revisions = []
    unused = []
    settings = []
    for line in lines:
        if line.startswith("revisions:"):
            names = line.partition(":")[2].split()
            if not names or revisions or not all(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9-]*", x) for x in names):
                raise RuntimeError("Invalid compiletest revision list")
            revisions = names
        elif line.startswith("unused-revision-names:"):
            names = line.partition(":")[2].split()
            if unused or not names or not all(re.fullmatch(r"b[01]{5}", x) for x in names):
                raise RuntimeError("Invalid unused revision names")
            unused = names
        else:
            match = re.fullmatch(r"(?:\[([\w-]+)\]\s*)?(.+)", line)
            if not match or match[2].startswith("["):
                raise RuntimeError("Invalid compiletest selector")
            settings.append(match.groups())
    # rustc cfg identifiers use the pinned compiletest normalization.
    selectors = revisions + unused
    names = [name.lower().replace("-", "_") for name in selectors]
    if len(set(names)) != len(names) or any(tag and tag not in selectors for tag, _ in settings):
        raise RuntimeError("Ambiguous or unknown compiletest revision")
    positive, negative = MIXED.get(name, ((), ()))
    if negative and (unused or set(revisions) != set(positive + negative)):
        raise RuntimeError("Unexpected mixed revision list")
    runs = {}
    for revision in selectors or [""]:
        flags = ["--cfg=" + revision.lower().replace("-", "_")] if revision else []
        years = None
        run_pass = False
        for tag, directive in settings:
            if tag and tag != revision:
                continue
            key, _, value = directive.partition(":")
            value = value.strip()
            if directive == "run-pass":
                run_pass = True
            elif tag in negative and directive == "check-fail":
                continue
            elif name.startswith(PATTERN) and directive == "dont-require-annotations: NOTE":
                continue
            elif not tag and directive in EXTRA_DIRECTIVES.get(name, ()):
                continue
            elif name == DROP_ORDER and tag == "e2021" and directive in {
                "run-rustfix", "rustfix-only-machine-applicable",
            }:
                # Execute the original program in both editions. Testing the
                # migration edits separately remains compiletest's job.
                continue
            elif name == SHUFFLE and directive == "ignore-backends: gcc":
                continue
            elif key == "edition" and years is None:
                years = editions(value)
            elif key == "compile-flags":
                flags.extend(compile_flags(tag, value))
            elif not tag and AUX["HELPER"].fullmatch(b"//@ " + directive.encode()):
                continue  # stage verifies each helper
            elif directive not in {
                "aux-bin:assert-sigpipe-disposition.rs",
                "ignore-cross-compile because aux-bin does not yet support it",
                "ignore-remote because aux-bin does not yet support it",
                "only-unix because SIGPIPE is a unix thing",
                "needs-threads", "needs-subprocess", "check-run-results",
                "needs-unwind",
                "min-llvm-version: 23",  # LLVM version of the pinned nightly control.
                "ignore-compare-mode-next-solver (explicit revisions)",
                "reference: macro.decl.follow-set.token-pat",
                "reference: macro.decl.follow-set.edition2021",
            }:
                raise RuntimeError("Unhandled compiletest revision directive")
        if revision in negative:
            if run_pass:
                raise RuntimeError("Unexpected run-pass on diagnostic revision")
            continue
        if not run_pass:
            raise RuntimeError("Missing run-pass for revision")
        if revision in unused:
            continue
        for year in years or ["2015"]:
            label = revision if revision and (not years or len(years) == 1) else f"{revision}@{year}"
            runs[label] = (year, flags)
    if positive and tuple(runs) != positive:
        raise RuntimeError("Unexpected runnable revisions")
    if not positive and len(runs) < 2:
        raise RuntimeError("Expected multiple runs for this test")
    return runs


def expand(sources):
    return [f"{case}:{label}" for case in CASES for label in matrix(sources["ui/" + case], case)]


def options(source, revision, name=""):
    runs = matrix(source, name)
    if revision not in runs:
        raise RuntimeError("Unknown compiletest revision")
    return runs[revision]
