"""Run native rustc UI binaries under each fixture's pinned compiler options."""
from pathlib import Path
import re
import runpy
import subprocess


CASES = """
cfg/cfg-version/cfg-version-expand.rs
extern/extern-prelude-no-speculative.rs
attributes/crate-name-attr-validation.rs
command/command-current-dir.rs
process/process-envs.rs
process/process-remove-from-env.rs
process/process-panic-after-fork.rs
command/command-argv0.rs
command/command-exec.rs
command/command-pre-exec.rs
consts/const_in_pattern/issue-73431.rs
env-macro/env-not-env.rs
env-macro/simple.rs
link-native-libs/issue-70093/link-directives.rs
macros/syntax-extension-cfg.rs
process/env-funky-keys.rs
process/exec-env.rs
process/fds-are-cloexec.rs
process/process-sigpipe.rs
process/process-spawn-with-unicode-params.rs
process/signal-exit-status.rs
std/fs-nul-byte-paths.rs
std/stdio-from.rs
test-attrs/test-vs-cfg-test.rs
threads-sendsync/spawning-with-debug.rs
threads-sendsync/sync-send-in-std.rs
compiletest-self-test/test-aux-bin.rs
runtime/on-broken-pipe/inherit.rs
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
const_prop/apfloat-f64-roundtrip.rs
const_prop/apfloat-remainder-regression.rs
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

# These tests/mir-opt sources have a terminating main or an explicit
# consumer below. Compare runtime behavior only.
ASYNC = ("skip-filecheck", "compile-flags: -Zmir-opt-level=0", "needs-unwind", "edition: 2024")
COROUTINE = "mir-opt/inline/inline_coroutine.rs"
DYN_TRAIT = "mir-opt/inline/dyn_trait.rs"
ASYNC_NO_PANIC = "mir-opt/coroutine/async_await_no_panic.rs"
MIR_RUNTIME = {
    **{f"mir-opt/building/custom/{name}.rs": ("skip-filecheck",)
       for name in ("arrays", "composite_return", "enums", "projections", "references")},
    "mir-opt/coroutine/async_closure_shims.rs": ("edition:2021", "skip-filecheck"),
    "mir-opt/coroutine/async_drop.rs": ASYNC,
    "mir-opt/coroutine/async_fn.rs": ASYNC,
    "mir-opt/inline/inline_trait_method.rs": ("compile-flags: -Z span_free_formats",),
    "mir-opt/inline/inline_trait_method_2.rs": (
        "compile-flags: -Z span_free_formats -Z mir-opt-level=4 -C debuginfo=full",),
    COROUTINE: ("compile-flags: -Zinline-mir-hint-threshold=1000 -C debuginfo=full",),
    DYN_TRAIT: ("compile-flags: -C debuginfo=full",),
    ASYNC_NO_PANIC: ("edition:2018", "compile-flags: -Zmir-opt-level=0 -Zasync-panic=false",
                     "needs-unwind"),
}
# Compile these files as unchanged libraries and invoke their public APIs.
# The inline coroutine's own main discards its first resume result.
CONSUMERS = {
    COROUTINE: """#![feature(coroutine_trait)]
extern crate fixture;
use std::any::Any;
use std::ops::{Coroutine, CoroutineState};
use std::pin::pin;

fn main() {
    for (arg, expected) in [(true, 7), (false, 13)] {
        // The opaque coroutine does not expose its Yield or Return types.
        let mut g = pin!(fixture::g());
        let CoroutineState::Yielded(value) = g.as_mut().resume(arg) else { panic!() };
        assert_eq!((&value as &dyn Any).downcast_ref::<i32>(), Some(&expected));
        let CoroutineState::Complete(value) = g.as_mut().resume(!arg) else { panic!() };
        assert_eq!((&value as &dyn Any).downcast_ref::<bool>(), Some(&!arg));
    }
}
""",
    DYN_TRAIT: """extern crate fixture;
use std::cell::Cell;
use fixture::Cache;

struct Counter(Cell<u32>);
impl Cache for Counter {
    type V = usize;
    fn store_nocache(&self) { self.0.set(self.0.get() + 1); }
}

fn main() {
    let c = Counter(Cell::new(0));
    fixture::mk_cycle(&c);
    assert_eq!(c.0.get(), 1);
    fixture::try_execute_query(&c);
    assert_eq!(c.0.get(), 2);
}
""",
    ASYNC_NO_PANIC: """use std::future::Future;
use std::pin::pin;
use std::task::{Context, Poll, Waker};

fn main() {
    let mut cx = Context::from_waker(Waker::noop());
    let mut fut = pin!(fixture::b());
    assert_eq!(fut.as_mut().poll(&mut cx), Poll::Ready(()));
    // The pinned -Zasync-panic=false fixture specifies this response.
    assert_eq!(fut.as_mut().poll(&mut cx), Poll::Pending);
}
""",
}
CASES.extend(MIR_RUNTIME)
DYNAMIC_DISPATCH = {
    "mir-opt/inline/inline_trait_method.rs": b"2\n",
    "mir-opt/inline/inline_trait_method_2.rs": b"Should be true: true\n",
}


def runtime_options(name, source, revision):
    lines = tuple(line[3:].strip() for line in source.decode().splitlines() if line.startswith("//@"))
    if revision or name not in MIR_RUNTIME or lines != MIR_RUNTIME[name]:
        raise RuntimeError("Unexpected MIR runtime fixture or directives")
    edition = "2015"
    flags = []
    for line in lines:
        if line.startswith("edition:"):
            edition = line.partition(":")[2].strip()
        elif line.startswith("compile-flags:"):
            flags.extend(line.partition(":")[2].split())
    return edition, flags


NATIVE = (
    "link-native-libs/lib-defaults.rs",
    "rfcs/rfc-1717-dllimport/1717-dllimport/library-override.rs",
)
CASES.extend(NATIVE)
INCLUDES = {
    "include-macros/normalization.rs": ["data.bin"],
    "macros/macro-include-items.rs": [
        "auxiliary/macro-include-items-expr.rs", "auxiliary/macro-include-items-item.rs",
    ],
    "macros/syntax-extension-source-utils.rs": ["syntax-extension-source-utils-files/includeme.fragment"],
    "modules/special_module_name_ignore.rs": ["auxiliary/dummy_lib.rs"],
}
CASES.extend(INCLUDES)
SIBLINGS = {
    "numbers-arithmetic/saturating-float-casts.rs": "saturating-float-casts-impl.rs",
    "parser/issues/issue-48508.rs": "issue-48508-aux.rs",
}


AUX = runpy.run_path(str(Path(__file__).with_name("rust-ui-aux.py")))
HELPERS = {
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


DYLIBS = {
    "sepcomp/sepcomp-lib.rs": ("sepcomp_lib",),
    "cross-crate/issue-64872/issue-64872.rs": ("b_reexport_obj",),
    "attributes/no_link/multiple-crates-and-no_link.rs": ("empty_crate_1",),
    "cross-crate/exporting-impl-from-root-causes-ice-2472.rs": ("exporting_impl_from_root_causes_ice_2472_b",),
    "imports/simple-dylib-import.rs": ("simple_dylib",),
    "link-native-libs/link-cfg-works.rs": ("link_cfg_works_transitive_dylib",),
    "linkage-attr/issue-12133-1.rs": ("issue_12133_dylib",),
    "linkage-attr/issue-12133-2.rs": ("issue_12133_dylib",),
    "linkage-attr/issue-12133-3.rs": ("issue_12133_dylib", "issue_12133_dylib2"),
    "linking/rlib-to-dylib-native-deps-inclusion-25185.rs": ("aux_25185_2",),
    "thread-local/tls-dylib-access.rs": ("tls_export",),
}
NATIVE += ("linking/rlib-to-dylib-native-deps-inclusion-25185.rs",)
PATH_DEPENDENCIES = {
    "sepcomp/sepcomp-lib.rs": ["sepcomp_lib.rs"],
    "cross-crate/issue-64872/issue-64872.rs": [
        "a_def_obj.rs", "b_reexport_obj.rs", "c_another_vtable_for_obj.rs", "d_chain_of_rlibs_and_dylibs.rs",
    ],
    "attributes/no_link/multiple-crates-and-no_link.rs": ["empty-crate-1.rs", "empty-crate-2.rs", "no_link-crate.rs"],
    "cross-crate/exporting-impl-from-root-causes-ice-2472.rs": ["exporting-impl-from-root-causes-ice-2472-b.rs"],
    "imports/simple-dylib-import.rs": ["bar=simple-dylib.rs"],
    "link-native-libs/link-cfg-works.rs": ["link-cfg-works-transitive-rlib.rs", "link-cfg-works-transitive-dylib.rs"],
    "linkage-attr/issue-12133-1.rs": ["issue-12133-rlib.rs", "issue-12133-dylib.rs"],
    "linkage-attr/issue-12133-2.rs": ["issue-12133-rlib.rs", "issue-12133-dylib.rs"],
    "linkage-attr/issue-12133-3.rs": ["issue-12133-rlib.rs", "issue-12133-dylib.rs", "issue-12133-dylib2.rs"],
    "linking/rlib-to-dylib-native-deps-inclusion-25185.rs": ["aux-25185-1.rs", "aux-25185-2.rs"],
    "thread-local/tls-dylib-access.rs": ["tls-rlib.rs", "tls-export.rs"],
    "compiletest-self-test/rustc-env.rs": ["env.rs"],
    "compiletest-self-test/aux-has-props.rs": ["aux_with_props.rs"],
    "proc-macro/env.rs": ["proc:env.rs"],
    "proc-macro/meta-macro.rs": ["make-macro.rs", "proc:meta-macro.rs"],
    "async-await/async-drop/async-drop-run-without-feature/async-drop-run-without-feature.rs":
        ["async_drop_crate_dep=async-drop-crate-dep.rs"],
    "delegation/generics/generics-aux-pass.rs": ["generics=generics.rs"],
    "delegation/recursive-delegation-pass.rs": ["recursive_delegation_aux=recursive-delegation-aux.rs"],
    "imports/simple-rlib-import.rs": ["bar=simple-rlib.rs"],
    "attributes/main-removed-2/main.rs": ["proc:tokyo.rs"],
    "rust-2018/uniform-paths/direct-renamed-extern-crate.rs": ["direct-renamed-extern-crate.rs"],
    "rust-2018/uniform-paths/glob-import-renamed-crate.rs": ["glob-import-renamed-crate.rs"],
    "rust-2018/uniform-paths/reexport-crate.rs": ["reexport-crate.rs"],
    "allocator/custom-in-block.rs": ["custom.rs", "helper.rs"],
    "allocator/custom-in-submodule.rs": ["custom.rs", "helper.rs"],
    "allocator/custom.rs": ["helper.rs"],
    "allocator/hygiene.rs": ["custom.rs", "helper.rs"],
    "allocator/no_std-alloc-error-handler-custom.rs": ["helper.rs"],
    "allocator/no_std-alloc-error-handler-default.rs": ["helper.rs"],
    "allocator/xcrate-use.rs": ["custom.rs", "helper.rs"],
    "allocator/xcrate-use2.rs": ["custom.rs", "custom-as-global.rs", "helper.rs"],
    "const-generics/issues/issue-68104-print-stack-overflow.rs": ["impl-const.rs"],
    "cross-crate/cci_capture_clause.rs": ["cci_capture_clause.rs"],
    "cross-crate/llvm-miscompile-MarkValue-MaybeLive.rs": ["llvm-miscompile-MarkValue-MaybeLive.rs"],
    "cross-crate/macro-generated-module-path-resolution.rs": ["macro-generated-module-path-resolution.rs"],
    "cross-crate/mut-ref-write-visible-after-unwind.rs": ["mut-ref-write-visible-after-unwind.rs"],
    "cross-crate/no-duplicate-symbols-with-codegen-units.rs": [
        "no-duplicate-symbols-with-codegen-units-cgu-test.rs",
        "no-duplicate-symbols-with-codegen-units-cgu-test-a.rs",
        "no-duplicate-symbols-with-codegen-units-cgu-test-b.rs",
    ],
    "debuginfo/cross-crate-multibyte-debuginfo.rs": ["cross-crate-multibyte-debuginfo.rs"],
    "drop/tail-expr-drop-order.rs": ["edition-2021-macros.rs", "edition-2024-macros.rs"],
    "entry-point/imported_main_local_codegen.rs": ["main_functions.rs"],
    "imports/import-crate-with-invalid-spans/main.rs": ["crate_with_invalid_spans.rs"],
    "iterators/rangefrom-overflow-2crates.rs": ["rangefrom-overflow-2crates-ocno.rs", "rangefrom-overflow-2crates-ocyes.rs"],
    "linkage-attr/linkage1.rs": ["linkage1.rs"],
    "linkage-attr/msvc-static-data-import.rs": ["msvc-static-data-import-lib.rs"],
    "macros/rfc-2011-nicer-assert-messages/all-not-available-cases.rs": ["common.rs"],
    "macros/rfc-2011-nicer-assert-messages/assert-without-captures-does-not-create-unnecessary-code.rs": ["common.rs"],
    "panic-handler/weak-lang-item-2.rs": ["weak-lang-items.rs"],
    "panic-runtime/abort-link-to-unwinding-crates.rs": ["exit-success-if-unwind.rs"],
    "privacy/reachable-unnameable-items.rs": ["reachable-unnameable-items.rs"],
    "proc-macro/debug/dump-debug-span-debug.rs": ["proc:macro-dump-debug.rs"],
    "proc-macro/expand-with-a-macro.rs": ["proc:expand-with-a-macro.rs"],
    "proc-macro/nested-macro-rules.rs": ["nested-macro-rules.rs", "proc:test-macros.rs"],
    "proc-macro/nodelim-groups.rs": ["proc:test-macros.rs"],
    "proc-macro/span-api-tests.rs": ["proc:span-api-tests.rs", "span-test-macros.rs"],
    "proc-macro/unsafe-mod.rs": ["proc:macro-only-syntax.rs"],
    "runtime/on-broken-pipe/error.rs": ["sigpipe-utils.rs"],
    "runtime/on-broken-pipe/kill.rs": ["sigpipe-utils.rs"],
    "runtime/on-broken-pipe/not-used.rs": ["sigpipe-utils.rs"],
    "sepcomp/sepcomp-cci.rs": ["sepcomp_cci_lib.rs"],
    "sepcomp/sepcomp-extern.rs": ["sepcomp-extern-lib.rs"],
    "target-feature/using-target-feature-unstable.rs": ["using-target-feature-unstable.rs"],
    "threads-sendsync/thread-local-extern-static.rs": ["thread-local-extern-static.rs"],
    "union/union-basic.rs": ["union.rs"],
}
CASES.extend(PATH_DEPENDENCIES)
HELPERS.update(PATH_DEPENDENCIES)

MINISIMD = ("simd/simd-bitmask.rs", "simd/simd-bitmask-notpow2.rs")
CASES.extend(MINISIMD)
HELPER_MODULES = {
    "debuginfo/cross-crate-multibyte-debuginfo.rs": "cross-crate-multibyte-debuginfo-comments.rs",
    "imports/import-crate-with-invalid-spans/main.rs": "crate_with_invalid_spans_macros.rs",
}


def output_file(name, stream):
    return "ui/" + name.removesuffix(".rs") + ".run." + stream


def files(case):
    name = case.partition(":")[0]
    if name in MINISIMD:
        return ["auxiliary/minisimd.rs"]
    if name in INCLUDES:
        return [f"ui/{Path(name).parent}/{child}" for child in INCLUDES[name]]
    if name in SIBLINGS:
        return [f"ui/{Path(name).parent}/{SIBLINGS[name]}"]
    members = [output_file(name, stream) for stream in CHECKED.get(name, ())]
    if name in HELPERS:
        members.extend(AUX["files"](name, HELPERS))
    if name in HELPER_MODULES:
        members.append(f"ui/{Path(name).parent}/auxiliary/{HELPER_MODULES[name]}")
    members.extend(AUX["bin_files"](name))
    return members


def stage(root, name, sources):
    source = sources["ui/" + name]
    if name in CONSUMERS:
        (root / "consumer.rs").write_text(CONSUMERS[name])
        with (root / "Cargo.toml").open("a") as manifest:
            manifest.write(f'[lib]\nname="fixture"\npath="ui/{name}"\n')
    checked = len(re.findall(rb"^//@[ \t]*check-run-results$", source, re.M))
    if checked != int(name in CHECKED):
        raise RuntimeError("Unexpected upstream output requirement")
    if name == "cross-crate/issue-64872/issue-64872.rs":
        manifest = root / "Cargo.toml"
        manifest.write_text('cargo-features = ["profile-rustflags"]\n' + manifest.read_text())
    if name in HELPERS:
        AUX["stage"](root, name, sources, HELPERS, DYLIBS.get(name, ()))
    elif AUX["HELPER"].search(source):
        raise RuntimeError("Unexpected auxiliary crate")
    if name == "compiletest-self-test/rustc-env.rs":
        (root / "build.rs").write_text('fn main() { println!("cargo:rustc-env=COMPILETEST_FOO=foo"); }')
    if name == "cfg/cfg-version/cfg-version-expand.rs":
        # Apply the version override only to rustc when compiling the driver.
        # Cargo and Rustle must probe their real compiler before the build.
        (root / "build.rs").write_text('fn main() { println!("cargo:rustc-env=RUSTC_OVERRIDE_VERSION_STRING=1.50.3"); }')
    if name in HELPER_MODULES:
        helper, = HELPERS[name]
        module = HELPER_MODULES[name]
        folder = root / "helpers" / Path(helper).stem.replace("-", "_")
        (folder / module).write_bytes(sources[f"ui/{Path(name).parent}/auxiliary/{module}"])
    if name in SIBLINGS or name in MINISIMD or name in INCLUDES:
        for path in files(name):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(sources[path])


def messages(name, artifacts, label):
    if name not in DYLIBS:
        return ()
    paths = {}
    for item in artifacts:
        if item.get("reason") == "compiler-artifact" and "dylib" in item["target"]["crate_types"]:
            if name == "sepcomp/sepcomp-lib.rs" and not any(
                    path.endswith(".rlib") and Path(path).is_file() for path in item["filenames"]):
                raise RuntimeError(f"{label} missing multiformat rlib")
            library, = [Path(path) for path in item["filenames"] if path.endswith(".so")]
            if not library.is_file() or item["fresh"]:
                raise RuntimeError(f"{label} missing fresh Rust dylib")
            paths[item["target"]["name"]] = library
    if set(paths) != set(DYLIBS[name]):
        raise RuntimeError(f"{label} unexpected Rust dylib targets")
    if name == "thread-local/tls-dylib-access.rs":
        # A static fallback would also pass the address-equality assertions.
        exe, = [item["executable"] for item in artifacts if item.get("executable")]
        dynamic = subprocess.run(["readelf", "-dW", exe], capture_output=True, timeout=15)
        needle = b"[" + paths["tls_export"].name.encode() + b"]"
        if dynamic.returncode or not any(b"(NEEDED)" in line and needle in line
                                         for line in dynamic.stdout.splitlines()):
            raise RuntimeError(f"{label} missing dynamic TLS access")
    return sorted({library.parent for library in paths.values()})


def check(name, sources, runs, compiler):
    if name in DYNAMIC_DISPATCH and runs != [(DYNAMIC_DISPATCH[name], b"")]:
        raise RuntimeError(f"{compiler} did not call the trait method override")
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
    "-O -Zmir-opt-level=3 -Cno-prepopulate-passes",
    "--extern LooksLikeExternCrate=/path/to/nowhere",
    "--check-cfg=cfg(this_is_aux)",
    "-lrust_test_helpers",
    "-lstatic=wronglibrary:rust_test_helpers",
    "--cfg foo --cfg qux=\"foo\"",
    "--cfg test",
    "--check-cfg=cfg(foo) --check-cfg=cfg(qux,values(\"foo\"))",
    "-Zlink-directives=no",
    "--cfg minisimd_const",
    "-C codegen-units=3",
    "-C opt-level=3",
    "-Ccodegen-units=1024",
    "-Z span-debug",
    "-Z span-debug -Z macro-backtrace",
    "-Z validate-mir",
    "-Zon-broken-pipe=kill",
    "-Ztranslate-remapped-path-to-local-path=yes",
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
            if match := re.fullmatch(r"--extern (\w+)", flags):
                # Cargo supplies --extern with the path it actually built.
                # Do not put it in global RUSTFLAGS on the dependency itself.
                helpers = AUX["HELPER"].findall(source)
                if len(helpers) != 1 or Path(helpers[0][1].decode()).stem.replace("-", "_") != match[1]:
                    raise RuntimeError("Unmatched explicit auxiliary extern")
                continue
            if flags == "--crate-name crate_name_attr_used -F unused-attributes":
                # The Cargo bin target supplies --crate-name exactly once.
                args.extend(["-F", "unused-attributes"])
                continue
            if flags not in FLAGS:
                raise RuntimeError("Unsupported upstream compiler options")
            args.extend(flags.split())
        elif AUX["HELPER"].fullmatch(b"//@ " + line.encode()):
            continue  # stage checks the exact auxiliary list
        elif line.startswith("reference: "):
            continue
        elif line not in {
            "needs-crate-type: dylib", "needs-dynamic-linking",
            *(f"ignore-{os} FIXME(madsmtm): For some reason the necessary dylib isn't copied to the remote?"
              for os in ("ios", "tvos", "watchos", "visionos")),
            "rustc-env:COMPILETEST_FOO=foo", "unset-rustc-env:PWD",
            "rustc-env: THE_CONST=1", "rustc-env:RUSTC_OVERRIDE_VERSION_STRING=1.50.3",
            "ignore-fuchsia Needs directory creation privilege",
            "ignore-fuchsia no fork", "ignore-tvos fork is prohibited", "ignore-watchos fork is prohibited",
            "ignore-tvos `Command::current_dir` requires fork, which is prohibited",
            "ignore-watchos `Command::current_dir` requires fork, which is prohibited",
            "no-prefer-dynamic We move the binary around, so do not depend dynamically on libstd",
            "ignore-vxworks no 'env'", "ignore-fuchsia no 'env'", "ignore-ios no 'env'",
            "ignore-tvos no 'env'", "ignore-watchos no 'env'", "ignore-visionos no 'env'",
            "exec-env:RUST_LOG=debug",
            "exec-env:TEST_EXEC_ENV=22",
            "ignore-android segfaults",
            "ignore-android since the dynamic linker sets a SIGPIPE handler (to do",
            "ignore-cross-compile - default-linker-libraries=yes doesn't play well with cross compiling",
            "ignore-fuchsia - missing __libc_start_main for some reason (#84733)",
            "ignore-fuchsia Filesystem manipulation privileged",
            "ignore-fuchsia Req. test-harness networking privileges",
            "ignore-fuchsia code returned as ZX_TASK_RETCODE_EXCEPTION_KILL, FIXME (#58590)",
            "ignore-fuchsia no 'execve'",
            "ignore-fuchsia no 'sh'",
            "ignore-fuchsia no execvp syscall",
            "ignore-fuchsia no execvp syscall provided",
            "ignore-haiku",
            "ignore-ios no 'sh'",
            "ignore-sgx ToSocketAddrs cannot be used for DNS Resolution",
            "ignore-sgx no execve",
            "ignore-sgx no files",
            "ignore-sgx unsupported",
            "ignore-tvos execvp is prohibited",
            "ignore-tvos no 'sh'",
            "ignore-visionos no 'sh'",
            "ignore-vxworks no 'sh'",
            "ignore-vxworks no execve",
            "ignore-wasm32 networking not available",
            "ignore-wasm32 no cwd",
            "ignore-wasm32 no execve",
            "ignore-wasm32 wasm runtimes aren't configured to inherit env vars yet",
            "ignore-watchos execvp is prohibited",
            "ignore-watchos no 'sh'",
            "only-unix (`code()` returns `None` if terminated by a signal on Unix)",
            "only-unix (this is a unix-specific test)",
            "only-unix SIGPIPE is a unix feature",
            "rustc-env: FOO=123abc",
            "rustc-env:MY_ENV=/",
            "unset-rustc-env:RUSTC_LOG_COLOR",
            "aux-bin: assert-inherit-sig_dfl.rs",
            "aux-bin: assert-inherit-sig_ign.rs",
            "aux-bin: print-it-works.rs",
            "ignore-cross-compile because aux-bin does not yet support it",
            "ignore-remote because aux-bin does not yet support it",
            "ignore-endian-big", "ignore-backends: gcc",
            "ignore-android no libc",
            "ignore-emscripten doesn't support this linkage",
            "ignore-emscripten no libc",
            "ignore-sgx no libc",
            "ignore-sgx weak linkage not permitted",
            "ignore-windows FIXME(134939): thread_local + no_mangle doesn't work on Windows",
            "needs-unwind Asserting on contents of error message",
            "only-unix because SIGPIPE is a unix thing",
            "only-x86_64",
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
