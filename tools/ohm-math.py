#!/usr/bin/env python3
"""Backport generic float intrinsics, stable funnel shifts and optimize to staged Ohm."""

import argparse
from pathlib import Path


def once(path, text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Ohm source in {path.name}")
    return text.replace(old, new)


def dispatch(traits, source):
    if "pub unsafe trait FloatPrimitive:" not in traits or "ConstFloatOps" in traits:
        raise SystemExit("Unexpected Ohm float primitive bounds")
    widths = ("f16", "f32", "f64", "f128")
    # name, per-width prefix, arguments. powf32 is powf::<f32>, whereas
    # powif32 takes a signed i32 exponent.
    runtime = (
        ("sqrt", "sqrt", "x: T"),
        ("powi", "powi", "a: T, x: i32"),
        ("powf", "pow", "a: T, x: T"),
    )
    constant = (
        ("fma", "fma", "a: T, b: T, c: T"),
        ("fmuladd", "fmuladd", "a: T, b: T, c: T"),
        ("floor", "floor", "x: T"),
        ("ceil", "ceil", "x: T"),
        ("trunc", "trunc", "x: T"),
        ("round", "round", "x: T"),
        ("round_ties_even", "round_ties_even_", "x: T"),
    )
    # Require a const implementation at definition time. A conditional
    # [const] bound would require downstream const calls to opt into
    # const_trait_impl, even for a concrete primitive.
    gate = '#[rustc_const_unstable(feature = "core_intrinsics", issue = "none")]'
    traits += f"""
/// Dispatch const math operations to the corresponding primitive intrinsic.
{gate}
pub const trait ConstFloatOps: FloatPrimitive {{
"""
    implementations = {ty: f"\n{gate}\nconst impl ConstFloatOps for {ty} {{\n" for ty in widths}
    for name, prefix, args in runtime + constant:
        is_const = (name, prefix, args) in constant
        if f"fn {name}<" in source:
            raise SystemExit(f"Unexpected existing generic {name}")
        values = ", ".join(arg.split(":")[0] for arg in args.split(", "))
        method = f"fn {name}({args.replace('T', 'Self')}) -> Self"
        if is_const:
            traits += f"    {method};\n"
            source += f"""
/// Dispatches {name} to the corresponding primitive intrinsic.
#[inline]
{gate}
pub const fn {name}<T: const bounds::ConstFloatOps>({args}) -> T {{
    T::{name}({values})
}}
"""
        else:
            source += f"""
intrinsic_dispatch_on_type! {{
    /// Dispatches {name} to the corresponding primitive intrinsic.
    #[inline]
    pub fn {name}<T: bounds::FloatPrimitive>({args}) -> T;
"""
        for ty in widths:
            target = prefix + ty
            signature = f"pub {'const ' if is_const else ''}fn {target}({args.replace('T', ty)}) -> {ty}"
            if source.count(signature) != 1:
                raise SystemExit(f"Unexpected Ohm signature for {target}")
            if is_const:
                implementations[ty] += f"    #[inline]\n    {method} {{ super::{target}({values}) }}\n"
            else:
                source += f"    {ty} => {{ {target}({values}) }}\n"
        if not is_const:
            source += "}\n"
    traits += "}\n" + "".join(body + "}\n" for body in implementations.values())
    return traits, source


def stabilize_funnel_shifts(library, updates, module):
    # 1.101 stabilized the four unsigned methods, not the underlying
    # intrinsics. Ohm's CTFE still evaluates their const trait fallback.
    # Keep it, including the track_caller and precondition checks.
    macro = library / "core/src/num/uint_macros.rs"
    methods = macro.read_text()
    old = 'feature = "funnel_shifts", issue = "145686"'
    new = 'feature = "funnel_shifts", since = "1.101.0"'
    for prefix in ("rustc_const_", ""):
        before = f'#[{prefix}unstable({old})]'
        if methods.count(before) != 4:
            raise SystemExit("Unexpected Ohm funnel shift gates")
        methods = methods.replace(before, f'#[{prefix}stable({new})]')
    for direction in ("shl", "shr"):
        signature = f"        pub const unsafe fn unchecked_funnel_{direction}("
        methods = once(macro, methods, signature,
                       "        #[rustc_allow_const_fn_unstable(const_trait_impl, core_intrinsics)]\n"
                       + signature)
    updates[macro] = methods.replace("        /// #![feature(funnel_shifts)]\n", "")

    intrinsics = updates[module]
    rotate = "rustc_allow_const_fn_unstable(const_trait_impl, funnel_shifts)"
    if intrinsics.count(old) != 4 or intrinsics.count(rotate) != 2:
        raise SystemExit("Unexpected Ohm funnel shift fallback")
    updates[module] = intrinsics.replace(old, 'feature = "core_intrinsics", issue = "none"').replace(
        rotate, "rustc_allow_const_fn_unstable(const_trait_impl, core_intrinsics)")
    for crate in ("core", "std", "stdarch/crates/core_arch"):
        path = library / crate / "src/lib.rs"
        gate = "    funnel_shifts,\n" if crate.startswith("stdarch/") else "#![feature(funnel_shifts)]\n"
        updates[path] = once(path, path.read_text(), gate, "")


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

    # Preserve Ohm's existing width-specific ABI and CTFE implementations.
    updates[bounds], updates[module] = dispatch(bounds.read_text(), module.read_text())
    stabilize_funnel_shifts(library, updates, module)
    for path, text in updates.items():
        path.write_text(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("library", type=Path)
    args = parser.parse_args()
    stage(args.compiler, args.library)
