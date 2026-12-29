"""Stage selected rustc run-pass helpers as offline Cargo path dependencies."""
from pathlib import Path
import re


# Driver first, then sibling auxiliary/ files in build order. proc: marks a proc macro.
# Only the files in this table are requested from the pinned source archive.
CASES = {}
for row in """
abi/cross-crate/anon-extern-mod-cross-crate-2.rs anon-extern-mod-cross-crate-1.rs
abi/extern/extern-crosscrate.rs extern-crosscrate-source.rs
abi/foreign/foreign-dupe.rs foreign_lib.rs
abi/foreign/invoke-external-foreign.rs foreign_lib.rs
cross-crate/address-insignificant.rs xcrate_address_insignificant.rs
cross-crate/associated-type-defaults.rs xcrate_associated_type_defaults.rs
cross-crate/cci_borrow.rs cci_borrow_lib.rs
cross-crate/cci_impl_exe.rs cci_impl_lib.rs
cross-crate/cci_iter_exe.rs cci_iter_lib.rs
cross-crate/cci_nested_exe.rs cci_nested_lib.rs
cross-crate/cci_no_inline_exe.rs cci_no_inline_lib.rs
cross-crate/const-cross-crate-const.rs cci_const.rs
cross-crate/const-cross-crate-extern.rs cci_const.rs
cross-crate/const-fn-evaluated-cross-crate.rs const-fn-evaluated-cross-crate.rs
cross-crate/construct-extern-struct-with-destructor.rs construct-extern-struct-with-destructor.rs
cross-crate/cross-crate-const-pat.rs cci_const.rs
cross-crate/cross-crate-map-usage-5521.rs aux-5521.rs
cross-crate/cross-crate-method-reexport.rs method_reexport_aux.rs
cross-crate/cross-crate-refcell-match.rs cross-crate-refcell-match.rs
cross-crate/cross-crate-trait-inheritance-on-default-method.rs cross-crate-trait-inheritance-on-default-method.rs
cross-crate/cross-crate-type-alias-with-nested-destructors.rs cross-crate-type-alias-with-nested-destructors.rs
cross-crate/cross-crate-unit-struct-reexport.rs aux-12660.rs
cross-crate/dyn-trait-lifetime-infer-metadata.rs dyn-trait-lifetime-infer-metadata.rs
cross-crate/extern-crate-and-impl-inside-method-body.rs extern-crate-and-impl-inside-method-body.rs
cross-crate/extern-generic-tuple-struct-construction.rs extern-generic-tuple-struct-construction.rs
cross-crate/extern-repr-enum-with-discriminant-cast.rs extern-repr-enum-with-discriminant-cast.rs
cross-crate/extern-trait-bound-with-array-associated-type.rs extern-trait-bound-with-array-associated-type.rs
cross-crate/fn-declared-inside-closure-body-cross-crate.rs fn-declared-inside-closure-body-cross-crate.rs
cross-crate/fn-local-impl-returned-as-trait-object.rs fn-local-impl-returned-as-trait-object.rs
cross-crate/for-loop-in-match-on-self.rs for-loop-in-match-on-self.rs
cross-crate/generic-fn-with-supertrait-bound-cross-crate.rs generic-fn-with-supertrait-bound-cross-crate.rs
cross-crate/generic-newtypes-cross-crate-usage-9155.rs aux-9155.rs
cross-crate/generic_fn_nested_return.rs xcrate_generic_fn_nested_return.rs
cross-crate/impl-extern-trait-with-associated-type.rs impl-extern-trait-with-associated-type.rs
cross-crate/imported-struct-not-confused-with-variant.rs imported-struct-not-confused-with-variant.rs
cross-crate/inline-cross-crate.rs inline-cross-crate.rs
cross-crate/inline-fn-with-trait-method-as-value.rs inline-fn-with-trait-method-as-value.rs
cross-crate/metadata-trait-serialization.rs kinds_in_metadata.rs
cross-crate/monomorphize-index-op-cross-crate.rs monomorphize-index-op-cross-crate.rs
cross-crate/moves-based-on-type-cross-crate.rs moves_based_on_type_lib.rs
cross-crate/nested-struct-in-polymorphic-impl-method.rs nested-struct-in-polymorphic-impl-method.rs
cross-crate/reexported-static-methods-cross-crate.rs reexported_static_methods.rs
cross-crate/reexported-structs-impls-link-error-9906.rs aux-9906.rs
cross-crate/stable-hash-for-trait-object-type.rs stable-hash-for-trait-object-type.rs
cross-crate/static-addresses.rs xcrate_static_addresses.rs
cross-crate/static-array-across-crate.rs pub_static_array.rs
cross-crate/static-init.rs static_init_aux.rs
cross-crate/static-method-returning-self-with-generics-7178.rs aux-7178.rs
cross-crate/static-with-cross-crate-regions-8259.rs aux-8259.rs
cross-crate/trait-lifetime-param.rs xcrate-trait-lifetime-param.rs
cross-crate/trait-object-projection-bounds-with-interning-order.rs trait-object-projection-bounds-with-interning-order.rs
cross-crate/transitive-crate-dependency-with-trait-impl.rs transitive-crate-dependency-with-trait-impl-a.rs transitive-crate-dependency-with-trait-impl-b.rs
cross-crate/tuple-struct-cross-crate-7899.rs aux-7899.rs
cross-crate/unit-struct-2.rs xcrate_unit_struct.rs
enum/issue-19340-1.rs issue-19340-1.rs
enum/namespaced-enum-emulate-flat-xc.rs namespaced_enum_emulate_flat.rs
enum/namespaced-enum-glob-import-xcrate.rs namespaced_enums.rs
enum/namespaced-enums-xcrate.rs namespaced_enums.rs
macros/attr-from-macro.rs attr-from-macro.rs
macros/macro-crate-def-only.rs macro_crate_def_only.rs
macros/macro-crate-nonterminal-renamed.rs macro_crate_nonterminal.rs
macros/macro-crate-nonterminal.rs macro_crate_nonterminal.rs
macros/macro-export-inner-module.rs macro_export_inner_module.rs
macros/macro-stability-rpass.rs unstable-macros.rs
macros/macro_with_super_2.rs macro_with_super_1.rs
macros/paths-in-macro-invocations.rs two_macros-rpass.rs
macros/proc_macro.rs proc:proc_macro_def.rs
methods/method-self-arg-aux1.rs method_self_arg1.rs
methods/method-self-arg-aux2.rs method_self_arg2.rs
modules/issue-13872.rs issue-13872-1.rs issue-13872-2.rs issue-13872-3.rs
privacy/deref-separate-compile-unit-6919.rs iss-6919.rs
privacy/impl-privacy-cross-crate-1.rs impl-privacy-cross-crate-1.rs
privacy/impl-privacy-cross-crate-2.rs impl-privacy-cross-crate-2.rs
privacy/priv-impl-prim-ty.rs priv-impl-prim-ty.rs
privacy/privacy-reexport.rs privacy_reexport.rs
privacy/pub-use-xcrate.rs pub_use_xcrate1.rs pub_use_xcrate2.rs
privacy/pub_use_mods_xcrate_exe.rs pub_use_mods_xcrate.rs
proc-macro/add-impl.rs proc:add-impl.rs
proc-macro/append-impl.rs proc:append-impl.rs
proc-macro/attr-args.rs proc:attr-args.rs
proc-macro/attr-on-trait.rs proc:attr-on-trait.rs
proc-macro/attr-stmt-expr-rpass.rs proc:attr-stmt-expr-rpass.rs
proc-macro/bang-macro.rs proc:bang-macro.rs
proc-macro/count_compound_ops.rs proc:count_compound_ops.rs
proc-macro/crate-var.rs proc:double.rs external-crate-var.rs
proc-macro/custom-attr-only-one-derive.rs proc:custom-attr-only-one-derive.rs
proc-macro/debug/dump-debug.rs proc:macro-dump-debug.rs
proc-macro/derive-attr-cfg.rs proc:derive-attr-cfg.rs
proc-macro/derive-b.rs proc:derive-b-rpass.rs
proc-macro/derive-expand-order.rs proc:multiple-derives.rs
proc-macro/derive-same-struct.rs proc:derive-same-struct.rs
proc-macro/derive-two-attrs.rs proc:derive-two-attrs.rs
proc-macro/derive-union.rs proc:derive-union.rs
proc-macro/empty-crate.rs proc:empty-crate.rs
proc-macro/gen-lifetime-token.rs proc:gen-lifetime-token.rs
proc-macro/is-available.rs proc:is-available.rs
proc-macro/issue-39889.rs proc:issue-39889.rs
proc-macro/issue-42708.rs proc:issue-42708.rs
proc-macro/issue-50061.rs proc:issue-50061.rs
proc-macro/lifetimes-rpass.rs proc:lifetimes-rpass.rs
proc-macro/load-two.rs proc:derive-atob.rs proc:derive-ctod.rs
proc-macro/macro-quote-cond.rs proc:cond_plugin.rs
proc-macro/macros-in-extern.rs proc:test-macros.rs
proc-macro/meta-delim.rs meta-delim.rs
proc-macro/modify-ast.rs proc:modify-ast.rs
proc-macro/negative-token.rs proc:negative-token.rs
proc-macro/not-joint.rs proc:not-joint.rs
proc-macro/quote/basic.rs proc:basic.rs
proc-macro/smoke.rs proc:derive-a.rs
proc-macro/struct-field-macro.rs proc:derive-nothing.rs
proc-macro/unsafe-foreign-mod.rs proc:macro-only-syntax.rs
rust-2021/reserved-prefixes-via-macro.rs proc:reserved-prefixes-macro-2018.rs
rust-2024/reserved-guarded-strings-via-macro.rs proc:reserved-guarded-strings-macro-2021.rs
traits/default-method/xc-2.rs xc.rs xc_2.rs
traits/default-method/xc.rs xc.rs
""".splitlines():
    if row:
        case, *helpers = row.split()
        CASES[case] = helpers


def files(case, cases=CASES):
    members = []
    for child in cases[case]:
        name = child.removeprefix("proc:")
        if not re.fullmatch(r"[\w-]+\.rs", name):
            raise RuntimeError("Unexpected auxiliary file name")
        members.append(f"ui/{Path(case).parent}/auxiliary/{name}")
    return members


HELPER = re.compile(rb"^//@[ \t]*(aux-build|proc-macro):[ \t]*([\w.-]+\.rs)$", re.M)


def driver(case, source, cases=CASES):
    """Pass all non-helper directives through the usual strict parser."""
    if case not in cases:
        raise RuntimeError("Unknown auxiliary driver")
    expected = cases[case]
    actual = [("proc:" if kind == b"proc-macro" else "") + name.decode()
              for kind, name in HELPER.findall(source)]
    if actual != expected:
        raise RuntimeError("Unexpected compiletest auxiliary list")
    return HELPER.sub(b"", source)


def dependencies(folder, names, prefix):
    with (folder / "Cargo.toml").open("a") as stream:
        stream.write("[dependencies]\n")
        for name in sorted(names):
            stream.write(f'{name} = {{ path = "{prefix}{name}" }}\n')


def stage(root, case, sources, cases=CASES):
    driver(case, sources["ui/" + case], cases)
    if not cases[case]:
        return
    packages = {}
    by_file = {}
    directives = HELPER.findall(sources["ui/" + case])
    for (kind, _), member in zip(directives, files(case, cases), strict=True):
        body = sources[member]
        text = body.decode()
        declared = re.search(r'^#!\[crate_name\s*=\s*"(\w+)"\]', text, re.M)
        name = declared[1] if declared else Path(member).stem.replace("-", "_")
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name) or name in packages or name == "ui_probe":
            raise RuntimeError("Invalid or duplicate helper crate name")
        edition = "2015"
        deps = packages.keys() & set(re.findall(r"\bextern crate (\w+)", text))
        for line in re.findall(r"^//@[ \t]*(.+)$", text, re.M):
            if match := re.fullmatch(r"edition:\s*(2015|2018|2021|2024)", line):
                edition = match[1]
            elif (dep := re.fullmatch(r"aux-build:\s*([\w.-]+\.rs)", line)) and dep[1] in by_file:
                deps.add(by_file[dep[1]])
            else:
                raise RuntimeError("Unexpected helper directive")
        folder = root / "helpers" / name
        folder.mkdir(parents=True)
        (folder / "lib.rs").write_bytes(body)
        (folder / "Cargo.toml").write_text(
            f'[package]\nname="{name}"\nversion="0.1.0"\nedition="{edition}"\n[lib]\npath="lib.rs"\n'
            + ('proc-macro=true\n' if kind == b"proc-macro" else ""))
        # Helpers are ordered. Keep transitive dependencies explicit instead
        # of exposing the driver's full set to each library.
        dependencies(folder, deps, "../")
        by_file[Path(member).name] = name
        packages[name] = deps
    dependencies(root, packages, "helpers/")
    packages["ui_probe"] = set(packages)
    # Keep the same --locked control and candidate builds, even with a
    # completely empty CARGO_HOME and no registry access.
    lock = "version = 4\n"
    for name, deps in sorted(packages.items()):
        lock += f'\n[[package]]\nname = "{name}"\nversion = "0.1.0"\n'
        if deps:
            lock += "dependencies = [\n" + "".join(f' "{dep}",\n' for dep in sorted(deps)) + "]\n"
    (root / "Cargo.lock").write_text(lock)
