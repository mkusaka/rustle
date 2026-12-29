"""Expose selected Rust 1.101 APIs already implemented in the pinned Ohm library."""
from pathlib import Path
import sys


def stage(library):
    replacements = {}

    def change(file, old, new, count=1):
        path = library / file
        text = replacements[path] if path in replacements else path.read_text()
        if text.count(old) != count:
            raise SystemExit(f"Unexpected Ohm API anchor in {file}: {old.splitlines()[0]}")
        replacements[path] = text.replace(old, new)

    def stable(feature, *, const=False):
        prefix = "rustc_const_" if const else ""
        return f'#[{prefix}stable(feature = "{feature}", since = "1.101.0")]'

    def expose(file, feature, issue, count=1, *, const=False):
        annotation = stable(feature)
        if const:
            annotation += "\n    " + stable(feature, const=True)
        change(file, f'#[unstable(feature = "{feature}", issue = "{issue}")]', annotation, count)

    # Preserve the existing method bodies and ABI. The older tree keeps
    # Rc and Arc in separate files, before the upstream rcs refactor.
    expose("alloc/src/sync.rs", "arc_is_unique", 138938)
    rc = "fn is_unique(this: &Self) -> bool {"
    change("alloc/src/rc.rs", rc, stable("arc_is_unique") + "\n    pub " + rc)
    expose("alloc/src/string.rs", "string_into_chars", 133125, 8)
    expose("alloc/src/vec/mod.rs", "vec_try_remove", 146954)
    change("alloc/src/vec/into_iter.rs",
           '#[unstable(feature = "allocator_ext", issue = "163177", implied_by = "allocator_api")]',
           stable("vec_into_iter_allocator"), 2)
    expose("core/src/slice/mod.rs", "slice_split_once", 112811, 2)
    for ty in ("const_ptr", "mut_ptr", "non_null"):
        file = f"core/src/ptr/{ty}.rs"
        expose(file, "pointer_try_cast_aligned", 141221)
        expose(file, "ptr_cast_slice", 149103, const=True)

    for collection in ("binary_heap", "linked_list", "vec_deque"):
        file = collection + (".rs" if collection == "linked_list" else "/mod.rs")
        for signature in ("len(&self) -> usize", "is_empty(&self) -> bool"):
            change("alloc/src/collections/" + file, "pub fn " + signature,
                   stable(f"const_{collection}_len", const=True) + "\n    pub const fn " + signature)
    for kind in ("map", "set"):
        change(f"alloc/src/collections/btree/{kind}.rs", """#[rustc_const_unstable(
        feature = "const_btree_len",
        issue = "71835",
        implied_by = "const_btree_new"
    )]""", stable("const_btree_len", const=True), 2)

    for crate in ("alloc", "std"):
        change(f"{crate}/src/lib.rs", "#![feature(ptr_cast_slice)]\n", "")
    change("std/src/lib.rs", "#![feature(slice_split_once)]\n", "")

    for path, text in replacements.items():
        path.write_text(text)


if __name__ == "__main__":
    stage(Path(sys.argv[1]))
