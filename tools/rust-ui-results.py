"""Pinned standalone run-pass programs with checked stdout or stderr."""
from pathlib import Path
import re
import runpy

CASES = """
async-await/async-drop/async-drop-array-step.rs
async-await/async-drop/async-drop-box-allocator.rs
async-await/async-drop/async-drop-box.rs
async-await/async-drop/async-drop-future-from-future.rs
async-await/async-drop/async-drop-future-in-sync-context.rs
async-await/async-drop/async-drop-glue-array.rs
async-await/async-drop/async-drop-glue-generic.rs
async-await/async-drop/async-drop-glue.rs
async-await/async-drop/async-drop-initial.rs
async-await/async-drop/async-drop-middle-drop.rs
async-await/async-drop/async-drop-open.rs
async-await/async-drop/async-drop-shim-proxy-164433.rs
async-await/async-drop/async-drop.rs
delegation/self-mapping-arguments.rs
delegation/self-mapping-output-from-wrap.rs
let-else/let-else-drop-order.rs
macros/macro-rules-attr-nested.rs
macros/macro-rules-attr.rs
macros/macro-rules-derive.rs
never_type/basic/impl-for-never.rs
numbers-arithmetic/apfloat-modulo-wrong.rs
pattern/deref-patterns/basic.rs
rfcs/rfc-2361-dbg-macro/dbg-macro-expected-behavior.rs
splat/splat-self.rs
supertrait-shadowing/assoc-type.rs
traits/dyn-drop-principal.rs
traits/trait-upcasting/multiple-supertraits-modulo-binder.rs
traits/trait-upcasting/multiple-supertraits-modulo-normalization.rs
""".split()

AUX = runpy.run_path(str(Path(__file__).with_name("rust-ui-aux.py")))
HELPERS = {f"async-await/async-closures/{case}.rs": ["block-on.rs"]
           for case in ("captures", "clone-closure", "drop", "overlapping-projs")}
CASES.extend(HELPERS)

EMPTY = {"supertrait-shadowing/assoc-type.rs", "numbers-arithmetic/apfloat-modulo-wrong.rs"}
DBG = "rfcs/rfc-2361-dbg-macro/dbg-macro-expected-behavior.rs"


def snapshot(case):
    stream = "stderr" if case == DBG else "stdout"
    return "ui/" + case.removesuffix(".rs") + ".run." + stream


def files(case):
    if case in EMPTY:
        return []
    members = [snapshot(case)]
    if case in HELPERS:
        members.extend(AUX["files"](case, HELPERS))
    return members


def stage(root, case, sources):
    if case in HELPERS:
        AUX["stage"](root, case, sources, HELPERS)


def driver(case, source):
    source, count = re.subn(rb"^//@[ \t]*check-run-results$", b"", source, flags=re.M)
    if case not in CASES or count != 1:
        raise RuntimeError("Missing or duplicate check-run-results directive")
    return AUX["driver"](case, source, HELPERS) if case in HELPERS else source


def check(case, sources, runs, compiler):
    if len(runs) != 1:
        raise RuntimeError("Expected one execution of checked driver")
    stdout, stderr = runs[0]
    if case in EMPTY:
        pair = (b"", b"")
    elif case == DBG:
        # compiletest spells the fixture directory as $DIR. Match the
        # exact relative file name used by this runner. Line and column
        # numbers, formatting and all remaining output stay byte-exact.
        expected = sources[snapshot(case)].replace(b"$DIR/", f"ui/{Path(case).parent}/".encode())
        pair = (b"", expected)
    else:
        pair = (sources[snapshot(case)], b"")
    for label, actual, wanted in zip(("stdout", "stderr"), (stdout, stderr), pair, strict=True):
        if actual != wanted:
            raise RuntimeError(f"{compiler} {label} differs from the upstream fixture")
