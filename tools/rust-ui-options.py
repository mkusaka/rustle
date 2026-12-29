"""Run native rustc UI binaries under each fixture's pinned compiler options."""
from pathlib import Path
import re
import runpy


CASES = """
array-slice-vec/vec-macro-no-std.rs
async-await/async-drop/ex-ice-132103.rs
async-await/issue-60709.rs
async-await/issues/issue-59972.rs
attributes/z-crate-attr/basic.rs
attributes/z-crate-attr/respect-existing-attrs.rs
cfg/cfg-in-crate-1.rs
cfg/cfg_attr.rs
cfg/cfgs-on-items.rs
cfg/conditional-compile.rs
cfg/crt-static-off-works.rs
codegen/i128-shift-overflow-check-76042.rs
codegen/issue-82859-slice-miscompile.rs
codegen/matrix-row-swap-54462.rs
codegen/maximal-hir-to-mir-coverage-flag.rs
codegen/slice-iter-enumerate-opt.rs
compile-flags/run-pass/repeated-debug-opt-flags.rs
const_prop/const-prop-ice3.rs
consts/const-eval/const_fn_ptr.rs
consts/const-eval/const_fn_ptr_fail.rs
consts/issue-66345.rs
consts/issue-67640.rs
consts/miri_unleashed/slice_eq.rs
debuginfo/impl-copy-function-debuginfo-58463.rs
debuginfo/issue-105386-debuginfo-ub.rs
deprecation/deprecated_main_function.rs
drop/drop_order_if_let_rescope.rs
eii/eii_impl_with_contract.rs
eii/track_caller.rs
errors/pic-linker.rs
float/conv-bits-runtime-const.rs
float/f16b.rs
float/target-has-reliable-nightly-float.rs
fmt/fmt_debug/full.rs
fmt/fmt_debug/none.rs
fmt/fmt_debug/shallow.rs
fmt/format-macro-no-std.rs
for-loop-while/for-loop-no-std.rs
functions-closures/parallel-codegen-closures.rs
half-open-range-patterns/half-open-range-pats-semantics.rs
iterators/fromrangeiter.rs
iterators/iter-filter-count-debug-check.rs
iterators/iter-sum-overflow-overflow-checks.rs
iterators/rangefrom-overflow-debug.rs
iterators/rangefrom-overflow-ndebug.rs
iterators/rangefrom-overflow-overflow-checks.rs
let-else/issue-99975.rs
let-else/let-else-temporary-lifetime.rs
lexer/lexer-crlf-line-endings-string-literal-doc-comment.rs
lifetimes/issue-84604.rs
lint/lint-cap.rs
lint/warn-ctypes-inhibit.rs
match/issue-115681.rs
match/match-float.rs
match/match-str-proper-optimization.rs
mir/debug-ref-undef.rs
mir/dont-use-operand-as-place-for-zst.rs
mir/dyn_metadata_sroa.rs
mir/issue-46845.rs
mir/issue-77002.rs
mir/issue-78496.rs
mir/mir-inlining/var-debuginfo-issue-67586.rs
mir/mir_overflow_off.rs
mir/validate/needs-reveal-all.rs
no_std/simple-runs.rs
numbers-arithmetic/int-abs-overflow.rs
numbers-arithmetic/next-power-of-two-overflow-debug.rs
numbers-arithmetic/overflow-attribute-works-1.rs
numbers-arithmetic/overflow-attribute-works-2.rs
numbers-arithmetic/saturating-float-casts.rs
numbers-arithmetic/wrapping-ops-under-mir-opts.rs
panic-runtime/abort.rs
panic-runtime/link-to-abort.rs
panic-runtime/link-to-unwind.rs
parser/issues/issue-48508.rs
precondition-checks/cfg-ub-checks-no.rs
precondition-checks/cfg-ub-checks-yes.rs
precondition-checks/zero-size-null.rs
recursion/many-statements-no-overflow.rs
rfcs/rfc-2091-track-caller/caller-location-fnptr-rt-ctfe-equiv.rs
static/static-align.rs
structs-enums/type-sizes.rs
thread-local/spawn-hook-atexit.rs
thread-local/tls.rs
threads-sendsync/tls-dtors-are-run-in-a-static-binary.rs
uninhabited/uninhabited-type-layout-computation-88150.rs
""".split()

SIBLINGS = {
    "numbers-arithmetic/saturating-float-casts.rs": "saturating-float-casts-impl.rs",
    "parser/issues/issue-48508.rs": "issue-48508-aux.rs",
}


AUX = runpy.run_path(str(Path(__file__).with_name("rust-ui-aux.py")))
HELPERS = {
    **{f"async-await/async-closures/{name}.rs": ["block-on.rs"]
       for name in ("captures", "clone-closure", "drop", "overlapping-projs")},
    "attributes/used_with_archive.rs": ["used_pre_main_constructor.rs"],
    "closures/2229_closure_analysis/match/partial-move-drop-order.rs": ["partial_move_drop_order_lib.rs"],
    "eii/linking/codegen_cross_crate.rs": ["codegen_cross_crate_other_crate.rs"],
    "eii/linking/track_caller_cross_crate.rs": ["track_caller_cross_other_crate.rs"],
    "eii/privacy1.rs": ["other_crate_privacy1.rs"],
    "eii/static/cross_crate_decl.rs": ["cross_crate_decl.rs"],
}
PANIC = "backtrace/synchronized-panic-handler.rs"
PIPE = "process/println-with-broken-pipe.rs"
LIFETIME = "lifetimes/temporary-lifetime-extension.rs"
EDITIONS = ("2015", "2018", "2021", "2024")
CHECKED = {
    **{case: ("stdout",) for case in HELPERS},
    **{f"eii/{name}.rs": ("stdout",) for name in (
        "default/local_crate", "default/local_crate_explicit", "linking/codegen_single_crate",
        "linking/same-symbol", "static/default", "static/default_explicit", "static/simple",
    )},
    "eii/static/same_address.rs": (),
    "runtime/stdout-before-main.rs": ("stdout",),
    "runtime/stdout-during-shutdown-unix.rs": ("stdout",),
    LIFETIME: ("stdout",),
    PANIC: ("stderr",),
    PIPE: ("stdout", "stderr"),
}
CASES.extend(case for case in CHECKED if case != LIFETIME)
CASES.extend(f"{LIFETIME}:{edition}" for edition in EDITIONS)


def output_file(name, stream):
    return "ui/" + name.removesuffix(".rs") + ".run." + stream


def files(case):
    name = case.partition(":")[0]
    if name in SIBLINGS:
        return [f"ui/{Path(name).parent}/{SIBLINGS[name]}"]
    members = [output_file(name, stream) for stream in CHECKED.get(name, ())]
    if name in HELPERS:
        members.extend(AUX["files"](name, HELPERS))
    return members


def stage(root, name, sources):
    source = sources["ui/" + name]
    checked = len(re.findall(rb"^//@[ \t]*check-run-results$", source, re.M))
    if checked != int(name in CHECKED):
        raise RuntimeError("Unexpected upstream output requirement")
    if name in HELPERS:
        AUX["stage"](root, name, sources, HELPERS)
    elif AUX["HELPER"].search(source):
        raise RuntimeError("Unexpected auxiliary crate")
    if name in SIBLINGS:
        for path in files(name):
            (root / path).write_bytes(sources[path])


def check(name, sources, runs, compiler):
    if name not in CHECKED:
        return
    if len(runs) != 1:
        raise RuntimeError("Expected one checked execution")
    for stream, actual in zip(("stdout", "stderr"), runs[0], strict=True):
        expected = sources[output_file(name, stream)] if stream in CHECKED[name] else b""
        if stream == "stderr" and name == PANIC:
            # Thread IDs are numbered by first occurrence in the harness.
            expected = expected.replace(b"$DIR/", b"ui/backtrace/")
            expected = expected.replace(b"$TID", b"0", 1).replace(b"$TID", b"1", 1)
        if stream == "stderr" and name == PIPE:
            expected = expected.replace(b"$TID", b"0")
            # Match upstream's LL:CC here. The compiler-to-compiler check
            # still compares exact line and column numbers independently.
            actual = re.sub(rb"( panicked at )(?:[^\r\n]*/)?std/src/io/stdio\.rs:\d+:\d+:",
                            rb"\1library/std/src/io/stdio.rs:LL:CC:", actual)
        if actual != expected:
            raise RuntimeError(f"{compiler} {stream} differs from upstream")

# Keep argument order, duplicates, and quoted cfg values. Reject unrelated
# flag combinations instead of forwarding arbitrary compiletest directives.
FLAGS = {
    "--cap-lints allow",
    '--cfg FOURTY_TWO="42" --cfg TRUE --check-cfg=cfg(FOURTY_TWO,values("42")) --check-cfg=cfg(TRUE)',
    "--cfg bar --check-cfg=cfg(bar) -D warnings",
    "--cfg fooA --cfg fooB --check-cfg=cfg(fooA,fooB,fooC,bar)",
    "--cfg set1 --cfg set2",
    "--check-cfg=cfg(target_has_reliable_f16,target_has_reliable_f128)",
    "--check-cfg=cfg(target_has_reliable_f16,target_has_reliable_f16_math,target_has_reliable_f128,target_has_reliable_f128_math)",
    "--check-cfg=cfg(target_has_reliable_f16b) -Copt-level=3",
    "-Aunused",
    "-C codegen_units=2",
    "-C debug_assertions=true",
    "-C debuginfo=2",
    "-C opt-level=1",
    "-C opt-level=2",
    "-C opt-level=3 -Zvalidate-mir",
    "-C overflow-checks",
    "-C overflow-checks=off",
    "-C overflow-checks=on",
    "-C overflow-checks=yes",
    "-C overflow_checks=false",
    "-C overflow_checks=true",
    "-C panic=abort",
    "-C target-feature=-crt-static -Z unstable-options",
    "-Ccodegen-units=1 -O",
    "-Cdebuginfo=0",
    "-Clink-args=-Wl,-z,text",
    "-Copt-level=0 -Cdebuginfo=2",
    "-Copt-level=3",
    "-Copt-level=3 -Cdebuginfo=2 -Zmir-opt-level=3",
    "-Copt-level=z -Cdebuginfo=2",
    "-Coverflow-checks=off -Ccodegen-units=1 -Copt-level=0",
    "-Cpanic=abort",
    "-Csymbol-mangling-version=v0",
    "-D improper-ctypes",
    "-O",
    "-O -C debug_assertions=no",
    "-O -C debug_assertions=yes",
    "-O -C overflow-checks=yes",
    "-Zon-broken-pipe=error",
    "-Z mir-opt-level=0",
    "-Z mir-opt-level=3 -C opt-level=0",
    "-Z mir-opt-level=3 -C opt-level=0 -C debuginfo=2",
    "-Z mir-opt-level=4",
    "-Z unleash-the-miri-inside-of-you",
    "-Z validate-mir -Z lint-mir",
    "-Zcrate-attr=feature(allocator_internals)",
    "-Zcrate-attr=feature(rustc_attrs)",
    "-Zfmt-debug=full",
    "-Zfmt-debug=none",
    "-Zfmt-debug=shallow",
    "-Zforce-unstable-if-unmarked",
    "-Zinline_mir=yes -Zmir-opt-level=0 -Zvalidate-mir",
    "-Zmaximal-hir-to-mir-coverage",
    "-Zmir-opt-level=0",
    "-Zmir-opt-level=0 -Copt-level=0 -Cdebug-assertions=yes",
    "-Zmir-opt-level=1",
    "-Zmir-opt-level=2 -Coverflow-checks=on",
    "-Zmir-opt-level=3 -Copt-level=0",
    "-Zmir-opt-level=5 -Zvalidate-mir",
    "-Zub-checks=no",
    "-Zub-checks=yes",
    "-Zunleash-the-miri-inside-of-you",
    "-Zvalidate-mir",
    "-Zvalidate-mir -Zinline-mir=yes",
    "-g",
    "-g -O -Zmir-opt-level=0 -Zinline-mir=y -Zmir-enable-passes=+ReferencePropagation",
    "-g -g -O -O",
}


def options(source, revision):
    # splitlines handles the CRLF lexer test. The original bytes go to rustc.
    lines = [line[3:].strip() for line in source.decode().splitlines() if line.startswith("//@")]
    if ("edition: 2015.." in lines) != bool(revision) or (revision and revision not in EDITIONS):
        raise RuntimeError("Unexpected edition revision")
    kinds = {"run-pass", "run-pass (ensure that const-prop is run)"}
    if sum(line in kinds for line in lines) != 1:
        raise RuntimeError("Expected a single run-pass directive")
    year = revision or "2015"
    args = []
    for line in lines:
        if match := re.fullmatch(r"edition:\s*(2015|2018|2021|2024)", line):
            year = match[1]
        elif line.startswith("compile-flags:"):
            flags = line.partition(":")[2].strip()
            if flags not in FLAGS:
                raise RuntimeError("Unsupported upstream compiler options")
            args.extend(flags.split())
        elif AUX["HELPER"].fullmatch(b"//@ " + line.encode()):
            continue  # stage checks the exact auxiliary list
        elif line.startswith("reference: "):
            continue
        elif line not in {
            "edition: 2015..", "check-run-results", "only-gnu", "only-linux", "ignore-apple",
            "ignore-emscripten", "exec-env:RUST_BACKTRACE=0", "ignore-fuchsia", "ignore-horizon",
            "ignore-android", "ignore-ios no 'head'", "ignore-tvos no 'head'", "ignore-watchos no 'head'",
            "ignore-visionos no 'head'", r'normalize-stderr: ".rs:\d+:\d+" -> ".rs:LL:CC"',
            r'normalize-stderr: "/rustc(?:-dev)?/[a-z0-9.]+/" -> ""',
            "run-pass", "run-pass (ensure that const-prop is run)", "only-unix",
            "needs-threads", "needs-unwind", "needs-subprocess", "no-prefer-dynamic",
            "needs-deterministic-layouts", "ignore-aix", "ignore-cross-compile", "ignore-macos",
            "ignore-windows", "ignore-windows-gnu", "ignore-emscripten dies with an LLVM error",
            "ignore-emscripten no no_std executables", "ignore-wasm different `main` convention",
            "ignore-musl - requires changing the linker which is hard",
            "ignore-nto Doesn't work without emulated TLS enabled (in LLVM)",
        }:
            raise RuntimeError("Unexpected compiler-options directive")
    return year, args
