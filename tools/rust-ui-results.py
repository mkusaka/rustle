"""Pinned standalone run-pass programs with checked stdout or stderr."""
from pathlib import Path
import re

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

EMPTY = {"supertrait-shadowing/assoc-type.rs", "numbers-arithmetic/apfloat-modulo-wrong.rs"}
DBG = "rfcs/rfc-2361-dbg-macro/dbg-macro-expected-behavior.rs"


def files(case):
    if case in EMPTY:
        return []
    stream = "stderr" if case == DBG else "stdout"
    return ["ui/" + case.removesuffix(".rs") + ".run." + stream]


def driver(case, source):
    source, count = re.subn(rb"^//@[ \t]*check-run-results$", b"", source, flags=re.M)
    if case not in CASES or count != 1:
        raise RuntimeError("Missing or duplicate check-run-results directive")
    return source


def check(case, sources, runs, compiler):
    if len(runs) != 1:
        raise RuntimeError("Expected one execution of checked driver")
    stdout, stderr = runs[0]
    if case in EMPTY:
        pair = (b"", b"")
    elif case == DBG:
        member, = files(case)
        # compiletest spells the fixture directory as $DIR. Match the
        # exact relative file name used by this runner. Line and column
        # numbers, formatting and all remaining output stay byte-exact.
        expected = sources[member].replace(b"$DIR/", f"ui/{Path(case).parent}/".encode())
        pair = (b"", expected)
    else:
        member, = files(case)
        pair = (sources[member], b"")
    for label, actual, wanted in zip(("stdout", "stderr"), (stdout, stderr), pair, strict=True):
        if actual != wanted:
            raise RuntimeError(f"{compiler} {label} differs from the upstream fixture")
