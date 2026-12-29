#!/usr/bin/env python3
"""Backport generic fmuladd and the stable optimize attribute to staged Ohm."""

import argparse
from pathlib import Path


def once(path, text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Ohm source in {path.name}")
    return text.replace(old, new)


def stage(compiler, library):
    attrs = compiler / "rustc_attr_parsing/src/attributes/codegen_attrs.rs"
    features = compiler / "rustc_feature/src"
    unstable = features / "unstable.rs"
    accepted = features / "accepted.rs"
    intrinsics = library / "core/src/intrinsics"
    bounds = intrinsics / "bounds.rs"
    module = intrinsics / "mod.rs"

    # The accepted targets and values already match the newer parser.
    # Move the gate as well, so existing #![feature(optimize_attribute)]
    # declarations receive the normal stable_features diagnostic.
    old = '    (unstable, optimize_attribute, "1.34.0", Some(54882)),\n'
    new = '    (accepted, optimize_attribute, "1.101.0", Some(54882)),\n'
    docs = "    /// Allows using `#[optimize(X)]`.\n"
    anchor = '    (accepted, offset_of_nested, "1.82.0", Some(120140)),\n'
    if "optimize_attribute" in accepted.read_text():
        raise SystemExit("Ohm already accepts the optimize attribute")
    updates = {
        attrs: once(attrs, attrs.read_text(), "const STABILITY: AttributeStability = unstable!(optimize_attribute);",
                    "const STABILITY: AttributeStability = AttributeStability::Stable;"),
        unstable: once(unstable, unstable.read_text(), docs + old, ""),
        accepted: once(accepted, accepted.read_text(), anchor, anchor + docs + new),
    }

    # Keep the compiler's per-width intrinsic ABI and its CTFE implementations.
    # The private bound limits dispatch to the same four primitives as core.
    source = module.read_text()
    traits = bounds.read_text()
    if "fn fmuladd<" in source or "RelaxedMulAdd" in traits or "pub unsafe trait FloatPrimitive:" not in traits:
        raise SystemExit("Unexpected Ohm float primitive bounds")
    traits += '''
/// Dispatch relaxed multiply-add to the matching primitive intrinsic.
#[rustc_const_unstable(feature = "core_intrinsics", issue = "none")]
pub const trait RelaxedMulAdd: FloatPrimitive {
    fn relaxed_mul_add(a: Self, b: Self, c: Self) -> Self;
}
'''
    for ty in ("f16", "f32", "f64", "f128"):
        signature = f"pub const fn fmuladd{ty}(a: {ty}, b: {ty}, c: {ty}) -> {ty}"
        if source.count(signature) != 1:
            raise SystemExit(f"Missing Ohm relaxed multiply-add for {ty}")
        traits += f'''
#[rustc_const_unstable(feature = "core_intrinsics", issue = "none")]
const impl RelaxedMulAdd for {ty} {{
    #[inline]
    fn relaxed_mul_add(a: Self, b: Self, c: Self) -> Self {{
        super::fmuladd{ty}(a, b, c)
    }}
}}
'''
    updates[bounds] = traits
    updates[module] = source + '''
/// Returns the product plus the addend, with or without intermediate rounding.
#[inline]
#[rustc_const_unstable(feature = "core_intrinsics", issue = "none")]
pub const fn fmuladd<T: [const] bounds::RelaxedMulAdd>(a: T, b: T, c: T) -> T {
    T::relaxed_mul_add(a, b, c)
}
'''
    for path, text in updates.items():
        path.write_text(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("library", type=Path)
    args = parser.parse_args()
    stage(args.compiler, args.library)
