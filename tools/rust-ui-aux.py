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
associated-consts/associated-const-cross-crate-const-eval.rs associated-const-cc-lib.rs
associated-consts/associated-const-cross-crate-defaults.rs associated-const-cc-lib.rs
associated-consts/associated-const-cross-crate.rs associated-const-cc-lib.rs
associated-consts/associated-const-match-patterns.rs empty-struct.rs
associated-type-bounds/fn-apit.rs fn-aux.rs
associated-type-bounds/fn-aux.rs fn-aux.rs
associated-type-bounds/fn-inline.rs fn-aux.rs
associated-type-bounds/fn-where.rs fn-aux.rs
associated-type-bounds/fn-wrap-apit.rs fn-aux.rs
associated-types/associated-types-cc.rs associated-types-cc-lib.rs
async-await/async-closures/async-fn-mut-for-async-fn.rs block-on.rs
async-await/async-closures/async-fn-once-for-async-fn.rs block-on.rs
async-await/async-closures/await-inference-guidance.rs block-on.rs
async-await/async-closures/box-deref-in-debuginfo.rs block-on.rs
async-await/async-closures/mutate.rs block-on.rs
async-await/async-fn-size.rs arc_wake.rs
async-await/await-into-future.rs issue-72470-lib.rs
async-await/drop-order/drop-order-for-async-fn-parameters-by-ref-binding.rs arc_wake.rs
async-await/drop-order/drop-order-for-locals-when-cancelled.rs arc_wake.rs
async-await/futures-api.rs arc_wake.rs
binop/augmented-assignments-cross-crate.rs augmented_assignments.rs
borrowck/trait-method-lifetime-substitution-5518.rs aux-5518.rs
builtin-superkinds/builtin-superkinds-capabilities-xc.rs trait_superkinds_in_metadata.rs
cfg/cfg_inner_static.rs cfg_inner_static.rs
codegen/llvm-pr32379.rs llvm_pr32379.rs
coercion/issue-39823.rs issue-39823.rs
coherence/coherence-bigint-int.rs coherence_lib.rs
coherence/coherence-bigint-vecint.rs coherence_lib.rs
coherence/coherence-blanket.rs coherence_lib.rs
coherence/coherence-covered-type-parameter.rs coherence_lib.rs
coherence/coherence-iterator-vec-any-elem.rs coherence_lib.rs
coherence/coherence-iterator-vec.rs coherence_lib.rs
coherence/coherence_copy_like.rs coherence_copy_like_lib.rs
coherence/cross-crate-specialization-check.rs cross-crate-specialization-check.rs
coherence/re-rebalance-coherence-default-generic-associated-type.rs re_rebalance_coherence_lib-rpass.rs
coherence/re-rebalance-coherence.rs re_rebalance_coherence_lib.rs
const-generics/cross_crate_complex.rs crayte.rs
const-generics/defaults/trait_object_lt_defaults.rs trait_object_lt_defaults_lib.rs
const-generics/generic_const_exprs/cross_crate.rs const_evaluatable_lib.rs
const-generics/legacy-const-generics.rs legacy-const-generics.rs
const-generics/type-dependent/non-local.rs type_dependent_lib.rs
consts/const-block-cross-crate-fn.rs cci_const_block.rs
consts/const-fn-stability-calls.rs const_fn_lib.rs
consts/const-mut-refs-crate.rs const_mut_refs_crate.rs
consts/const_in_pattern/cross-crate-pass.rs consts.rs
consts/issue-17718.rs issue-17718-aux.rs
coroutine/xcrate-reachable.rs xcrate-reachable.rs
coroutine/xcrate.rs xcrate.rs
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
cross-crate/optimized-closure-with-debug-info-cross-crate.rs optimized-closure-with-debug-info-cross-crate-1.rs optimized-closure-with-debug-info-cross-crate-2.rs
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
definition-reachable/field-method.rs field-method-macro.rs
definition-reachable/nested-fn.rs nested-fn-macro.rs
definition-reachable/private-use.rs private-use-macro.rs
derives/derive-no-std.rs derive-no-std.rs
drop/dropck-eyepatch-extern-crate.rs dropck_eyepatch_extern_crate.rs
drop/issue-10028.rs issue-10028.rs
drop/use_inline_dtor.rs inline_dtor.rs
duplicate/inherent-impls-overlap-check/no-overlap.rs proc:repeat.rs
dyn-keyword/methods-with-mut-trait-and-polymorphic-objects-issue-8401.rs aux-8401.rs
editions/edition-keywords-2015-2015.rs edition-kw-macro-2015.rs
editions/edition-keywords-2015-2018.rs edition-kw-macro-2018.rs
editions/edition-keywords-2018-2015.rs edition-kw-macro-2015.rs
editions/edition-keywords-2018-2018.rs edition-kw-macro-2018.rs
entry-point/imported_main_from_extern_crate.rs main_functions.rs
enum-discriminant/issue-41394-rpass.rs issue-41394.rs
enum/issue-19340-1.rs issue-19340-1.rs
enum/namespaced-enum-emulate-flat-xc.rs namespaced_enum_emulate_flat.rs
enum/namespaced-enum-glob-import-xcrate.rs namespaced_enums.rs
enum/namespaced-enums-xcrate.rs namespaced_enums.rs
extern/extern-calling-convention-test.rs extern_calling_convention.rs
extern/extern-mod-ordering-exe.rs extern_mod_ordering_lib.rs
extern/extern-take-value.rs extern-take-value.rs
extern/extern_fat_drop.rs fat_drop.rs
extern/no-mangle-associated-fn.rs no-mangle-associated-fn.rs
feature-gates/feature-gate-public_private_dependencies.rs pub_dep.rs
functions-closures/fn-abi.rs fn-abi.rs
generics/generic-default-type-params-cross-crate.rs default_type_params_xc.rs
generics/generic-impl-method-match-autoderef-18514.rs generic-impl-method-match-autoderef-18514.rs
hygiene/cross-crate-codegen-attrs.rs codegen-attrs.rs
hygiene/cross-crate-fields.rs fields.rs
hygiene/cross-crate-methods.rs methods.rs
hygiene/cross-crate-variants.rs variants.rs
hygiene/nested-dollar-crate.rs nested-dollar-crate.rs
hygiene/xcrate.rs xcrate.rs
impl-trait/xcrate.rs xcrate.rs
impl-trait/xcrate_simple.rs xcrate.rs
imports/extern-crate-alias-impl-method.rs extern-crate-alias-impl-method-aux.rs
imports/extern-crate-indirect-fn-ptr.rs extern-crate-indirect-fn-ptr-aux-1.rs extern-crate-indirect-fn-ptr-aux-2.rs
imports/extern-crate-no-prefer-dynamic.rs extern-crate-no-prefer-dynamic-aux-1.rs extern-crate-no-prefer-dynamic-aux-2.rs
imports/extern-transmute.rs extern-transmute-aux.rs
imports/pub-use-link-errors-9968.rs aux-9968.rs
imports/typeid-cross-crate.rs typeid-cross-crate-aux.rs
imports/unused-cross-crate-import.rs unused-cross-crate-import-aux-1.rs unused-cross-crate-import-aux-2.rs
imports/unused-extern-crate.rs unused-extern-crate-aux.rs
inference/inference_unstable.rs inference_unstable_iterator.rs inference_unstable_itertools.rs
inference/issue-81522.rs inference_unstable_iterator.rs inference_unstable_itertools.rs
intrinsics/intrinsic-inline-cc.rs cci_intrinsic.rs
lifetimes/lifetime-inference-across-mods.rs lifetime-inference-across-mods.rs
lint/unused-qualification-in-derive-expansion.rs proc:add-impl.rs
macros/attr-from-macro.rs attr-from-macro.rs
macros/macro-crate-def-only.rs macro_crate_def_only.rs
macros/macro-crate-nonterminal-renamed.rs macro_crate_nonterminal.rs
macros/macro-crate-nonterminal.rs macro_crate_nonterminal.rs
macros/macro-export-inner-module.rs macro_export_inner_module.rs
macros/macro-quote-test.rs proc:hello_macro.rs
macros/macro-stability-rpass.rs unstable-macros.rs
macros/macro_with_super_2.rs macro_with_super_1.rs
macros/paths-in-macro-invocations.rs two_macros-rpass.rs
macros/proc_macro.rs proc:proc_macro_def.rs
methods/method-self-arg-aux1.rs method_self_arg1.rs
methods/method-self-arg-aux2.rs method_self_arg2.rs
mir/mir_refs_correct.rs mir_external_refs.rs
modules/issue-13872.rs issue-13872-1.rs issue-13872-2.rs issue-13872-3.rs
overloaded/overloaded-autoderef-xcrate.rs overloaded_autoderef_xc.rs
packed/packed-struct-size-xc.rs packed.rs
pattern/cross-crate-enum-pattern.rs cross-crate-enum-pattern.rs
pattern/tuple-struct-cross-crate.rs tuple-struct-cross-crate-aux.rs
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
reachable/issue-11225-1.rs issue-11225-1.rs
reachable/issue-11225-2.rs issue-11225-2.rs
reachable/issue-11225-3.rs issue-11225-3.rs
resolve/blind-item-mixed-crate-use-item.rs blind-item-mixed-crate-use-item-foo.rs blind-item-mixed-crate-use-item-foo2.rs
resolve/resolve-conflict-local-vs-glob-import.rs resolve-conflict-local-vs-glob-import-a.rs resolve-conflict-local-vs-glob-import-b.rs
resolve/shadow-primitives.rs i8.rs
rust-2021/reserved-prefixes-via-macro.rs proc:reserved-prefixes-macro-2018.rs
rust-2024/reserved-guarded-strings-via-macro.rs proc:reserved-guarded-strings-macro-2021.rs
self/explicit_self_xcrate_exe.rs explicit_self_xcrate.rs
specialization/cross-crate-defaults.rs cross_crates_defaults.rs
specialization/defaultimpl/allowed-cross-crate.rs go_trait.rs
specialization/specialization-allowed-cross-crate.rs go_trait.rs
specialization/specialization-cross-crate-no-gate.rs specialization_cross_crate.rs
specialization/specialization-cross-crate.rs specialization_cross_crate.rs
static/nested_item_main.rs nested_item.rs
statics/check-recursion-foreign.rs check_static_recursion_foreign_helper.rs
statics/inner-static.rs inner_static.rs
statics/static-fn-inline-xc.rs static_fn_inline_xc_aux.rs
statics/static-fn-trait-xc.rs static_fn_trait_xc_aux.rs
statics/static-function-pointer-xc.rs static-function-pointer-aux.rs
statics/static-method-xcrate.rs static-methods-crate.rs
statics/static-mut-xc.rs static_mut_xc.rs
structs-enums/class-poly-methods-cross-crate.rs cci_class_6.rs
structs-enums/classes-cross-crate.rs cci_class_4.rs
structs-enums/empty-struct-braces.rs empty-struct.rs
structs-enums/struct-aliases-xcrate.rs xcrate_struct_aliases.rs
structs-enums/struct-destructuring-cross-crate.rs struct_destructuring_cross_crate.rs
structs-enums/struct_variant_xc.rs struct_variant_xc_aux.rs
structs-enums/struct_variant_xc_match.rs struct_variant_xc_aux.rs
structs/btree-struct-usage-8044.rs aux-8044.rs
structs/cross-crate-newtype-struct-pat.rs newtype_struct_xc.rs
structs/default-field-values/support.rs struct_field_default.rs
structs/newtype-struct-xc-2.rs newtype_struct_xc.rs
structs/newtype-struct-xc.rs newtype_struct_xc.rs
symbol-names/same-symbol-name-for-inner-statics-9188.rs aux-9188.rs
traits/alias/import-cross-crate.rs greeter.rs
traits/anon_trait_static_method_exe.rs anon_trait_static_method_lib.rs
traits/conditional-model-fn.rs go_trait.rs
traits/default-method-fn-call-9123.rs aux-9123.rs
traits/default-method/xc-2.rs xc.rs xc_2.rs
traits/default-method/xc.rs xc.rs
traits/impl.rs traitimpl.rs
traits/inheritance/auto-xc-2.rs auto_xc_2.rs
traits/inheritance/auto-xc.rs auto_xc.rs
traits/inheritance/cross-trait-call-xc.rs xc_call.rs
traits/inheritance/overloading-xc-exe.rs overloading_xc.rs
traits/safety-ok-cc.rs trait_safety_lib.rs
type/typeid-consistency.rs typeid-consistency-aux1.rs typeid-consistency-aux2.rs
unboxed-closures/cross-crate-generic-fn-in-closure.rs cross-crate-generic-fn-in-closure.rs
unboxed-closures/unboxed-closures-cross-crate.rs unboxed-closures-cross-crate.rs
uniform-paths/issue-53691.rs issue-53691.rs
unstable-feature-bound/unstable_impl_codegen.rs unstable_impl_codegen_aux2.rs
view-types/hygiene.rs hygiene.rs
where-clauses/where-clauses-cross-crate.rs where_clauses_xc.rs
""".splitlines():
    if row:
        case, *helpers = row.split()
        CASES[case] = helpers


# Support crates pulled in only by another auxiliary. Keep these out of
# the driver crate's extern prelude and preserve their build order.
PRIVATE = {
    "unstable-feature-bound/unstable_impl_codegen.rs": ["unstable_impl_codegen_aux1.rs"],
}


def files(case, cases=CASES):
    members = []
    for child in [*PRIVATE.get(case, ()), *cases[case]]:
        name = child.removeprefix("proc:").rpartition("=")[2]
        if not re.fullmatch(r"[\w-]+\.rs", name):
            raise RuntimeError("Unexpected auxiliary file name")
        members.append(f"ui/{Path(case).parent}/auxiliary/{name}")
    return members


HELPER = re.compile(rb"^//@[ \t]*(aux-build|proc-macro|aux-crate):[ \t]*((?:\w+=)?[\w.-]+\.rs)$", re.M)


def driver(case, source, cases=CASES):
    """Pass all non-helper directives through the usual strict parser."""
    if case not in cases:
        raise RuntimeError("Unknown auxiliary driver")
    expected = cases[case]
    for kind, value in HELPER.findall(source):
        if (kind == b"aux-crate") != (b"=" in value):
            raise RuntimeError("Invalid auxiliary crate alias")
    actual = [("proc:" if kind == b"proc-macro" else "") + name.decode()
              for kind, name in HELPER.findall(source)]
    if actual != expected:
        raise RuntimeError("Unexpected compiletest auxiliary list")
    return HELPER.sub(b"", source)


def dependencies(folder, names, prefix, aliases=None):
    with (folder / "Cargo.toml").open("a") as stream:
        stream.write("[dependencies]\n")
        for name in sorted(names):
            key = (aliases or {}).get(name, name)
            package = f'package = "{name}", ' if key != name else ""
            stream.write(f'{key} = {{ {package}path = "{prefix}{name}" }}\n')


def stage(root, case, sources, cases=CASES, dylibs=()):
    driver(case, sources["ui/" + case], cases)
    if not cases[case]:
        return
    packages = {}
    by_file = {}
    private = PRIVATE.get(case, ())
    directives = [(b"aux-build", name.encode()) for name in private]
    directives.extend(HELPER.findall(sources["ui/" + case]))
    aliases = {}
    build_scripts = {}
    host_only = set()
    for (kind, value), member in zip(directives, files(case, cases), strict=True):
        body = sources[member]
        text = body.decode()
        declared = re.search(r'^#!\[crate_name\s*=\s*"(\w+)"\]', text, re.M)
        name = declared[1] if declared else Path(member).stem.replace("-", "_")
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name) or name in packages or name == "ui_probe":
            raise RuntimeError("Invalid or duplicate helper crate name")
        if kind == b"aux-crate":
            alias = value.decode().partition("=")[0]
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", alias) or alias == "ui_probe":
                raise RuntimeError("Invalid auxiliary crate alias")
            aliases[name] = alias
        edition = "2015"
        profile = {}
        deps = packages.keys() & set(re.findall(r"\bextern crate (\w+)", text))
        for line in re.findall(r"^//@[ \t]*(.+)$", text, re.M):
            if match := re.fullmatch(r"edition:\s*(2015|2018|2021|2024)", line):
                edition = match[1]
            elif line in {"no-prefer-dynamic",
                          "no-prefer-dynamic explicitly test with crates that are built as an archive"}:
                continue
            elif (case, name, line) == ("proc-macro/meta-macro.rs", "make_macro", "force-host"):
                host_only.add(name)
            elif (case, name, line) == ("compiletest-self-test/aux-has-props.rs", "aux_with_props",
                                        "compile-flags: --cfg=this_is_aux"):
                build_scripts[name] = "rustc-cfg=this_is_aux"
            elif (case, name, line) == ("compiletest-self-test/rustc-env.rs", "env",
                                        "rustc-env:COMPILETEST_BAR=bar"):
                build_scripts[name] = "rustc-env=COMPILETEST_BAR=bar"
            elif line == "compile-flags: -Cprefer-dynamic" and name in dylibs:
                continue  # Cargo builds dylib targets with prefer-dynamic
            elif case == "sepcomp/sepcomp-lib.rs" and line == "compile-flags: -C codegen-units=3 --crate-type=rlib,dylib -g":
                profile.update({"codegen-units": 3, "debug": 2})
            elif case == "cross-crate/issue-64872/issue-64872.rs" and line in {
                "compile-flags: -C debuginfo=2", "compile-flags: -C debuginfo=2 -C prefer-dynamic",
            }:
                profile["debug"] = 2
                if name == "d_chain_of_rlibs_and_dylibs":
                    profile["rustflags"] = '["-Cprefer-dynamic"]'
            elif line == "compile-flags: -C opt-level=3":
                profile["opt-level"] = 3
            elif line in {"compile-flags: --crate-type=lib",
                          "compile-flags: -Ccodegen-units=2 --crate-type=lib"}:
                # Both are ordinary Rust libraries in this path workspace.
                if "-Ccodegen-units=2" in line:
                    profile["codegen-units"] = 2
            elif line in {"compile-flags: -C overflow-checks=no", "compile-flags: -C overflow-checks=yes"}:
                profile["overflow-checks"] = "true" if line.endswith("=yes") else "false"
            elif line == "compile-flags: -g":
                profile["debug"] = 2
            elif (dep := re.fullmatch(r"aux-build:\s*([\w.-]+\.rs)", line)) and dep[1] in by_file:
                deps.add(by_file[dep[1]])
            else:
                raise RuntimeError("Unexpected helper directive")
        if profile:
            with (root / "Cargo.toml").open("a") as stream:
                stream.write(f"[profile.dev.package.{name}]\n")
                for key, value in profile.items():
                    stream.write(f"{key} = {value}\n")
        if case == "sepcomp/sepcomp-lib.rs" and name == "sepcomp_lib":
            crate_type = 'crate-type=["rlib","dylib"]\n'
        elif name in dylibs:
            if kind == b"proc-macro" or b'crate_type = "rlib"' in body:
                raise RuntimeError("Unexpected dylib helper")
            crate_type = 'crate-type=["dylib"]\n'
        else:
            crate_type = 'proc-macro=true\n' if kind == b"proc-macro" else ''
        folder = root / "helpers" / name
        folder.mkdir(parents=True)
        (folder / "lib.rs").write_bytes(body)
        if name in build_scripts:
            (folder / "build.rs").write_text('fn main() { println!("cargo:' + build_scripts[name] + '"); }')
        (folder / "Cargo.toml").write_text(
            f'[package]\nname="{name}"\nversion="0.1.0"\nedition="{edition}"\n[lib]\npath="lib.rs"\n'
            + crate_type)
        # Helpers are ordered. Keep transitive dependencies explicit instead
        # of exposing the driver's full set to each library.
        dependencies(folder, deps, "../")
        by_file[Path(member).name] = name
        packages[name] = deps
    # force-host must be reachable through the proc macro only. A direct
    # dependency would cause Cargo to build the helper for the target too.
    if host_only and (packages.get("meta_macro") != host_only or host_only != {"make_macro"}):
        raise RuntimeError("Missing host-only proc-macro dependency")
    direct = set(packages) - {by_file[name] for name in private} - host_only
    if len({aliases.get(name, name) for name in direct}) != len(direct):
        raise RuntimeError("Duplicate auxiliary crate alias")
    dependencies(root, direct, "helpers/", aliases)
    packages["ui_probe"] = direct
    # Keep the same --locked control and candidate builds, even with a
    # completely empty CARGO_HOME and no registry access.
    lock = "version = 4\n"
    for name, deps in sorted(packages.items()):
        lock += f'\n[[package]]\nname = "{name}"\nversion = "0.1.0"\n'
        if deps:
            lock += "dependencies = [\n" + "".join(f' "{dep}",\n' for dep in sorted(deps)) + "]\n"
    (root / "Cargo.lock").write_text(lock)


# Child programs have their own compile options. Compiling them as bins of
# the driver package would give both sides the same SIGPIPE disposition.
AUX_BINS = {
    "compiletest-self-test/test-aux-bin.rs": ["print-it-works.rs"],
    "runtime/on-broken-pipe/child-processes.rs": ["assert-sigpipe-disposition.rs"],
    "runtime/on-broken-pipe/inherit.rs": ["assert-inherit-sig_dfl.rs", "assert-inherit-sig_ign.rs"],
}
BIN_DIRECTIVES = {
    "print-it-works.rs": [],
    "assert-sigpipe-disposition.rs": ["compile-flags: -Cpanic=abort", "no-prefer-dynamic so panic=abort works"],
    **{child: ["aux-crate: sigpipe_utils=sigpipe-utils.rs", "compile-flags: -Zon-broken-pipe=inherit"]
       for child in AUX_BINS["runtime/on-broken-pipe/inherit.rs"]},
}


def bin_files(name):
    if name not in AUX_BINS:
        return []
    folder = f"ui/{Path(name).parent}/auxiliary"
    members = [f"{folder}/{child}" for child in AUX_BINS[name]]
    if name == "runtime/on-broken-pipe/inherit.rs":
        members.append(f"{folder}/sigpipe-utils.rs")
    return members


def build_bins(root, name, sources, command, env, build, check_trace):
    children = AUX_BINS.get(name, [])
    actual = re.findall(rb"^//@[ \t]*aux-bin:[ \t]*([-\w.]+)$", sources["ui/" + name], re.M)
    if actual != [child.encode() for child in children]:
        raise RuntimeError("Unexpected auxiliary executable list")
    if not children:
        return
    dest = root / "auxiliary/bin"
    dest.mkdir(parents=True, exist_ok=True)
    rustle = "rustle" in command
    for child in children:
        member = f"ui/{Path(name).parent}/auxiliary/{child}"
        body = sources[member]
        lines = re.findall(r"^//@[ \t]*(.+)$", body.decode(), re.M)
        if lines != BIN_DIRECTIVES[child]:
            raise RuntimeError("Unexpected auxiliary executable directives")
        folder = root / ("rustle-bin" if rustle else "control-bin") / Path(child).stem
        folder.mkdir(parents=True)
        (folder / "Cargo.toml").write_text(
            '[package]\nname="ui_probe"\nversion="0.1.0"\nedition="2015"\n[workspace]\n'
            '[[bin]]\nname="ui_probe"\npath="main.rs"\n')
        (folder / "main.rs").write_bytes(body)
        (folder / "Cargo.lock").write_text('version = 4\n\n[[package]]\nname = "ui_probe"\nversion = "0.1.0"\n')
        if lines and lines[0].startswith("aux-crate:"):
            helper = Path(member).parent / "sigpipe-utils.rs"
            stage(folder, name, {"ui/" + name: body, str(helper): sources[str(helper)]},
                  {name: ["sigpipe_utils=sigpipe-utils.rs"]})
        child_env = dict(env, CARGO_TARGET_DIR=str(folder / "target"))
        args = [arg for arg in child_env.pop("CARGO_ENCODED_RUSTFLAGS", "").split("\x1f")
                if arg.startswith("--extern=libc=")]
        child_env.pop("RUSTFLAGS", None)
        args.extend(line.partition(": ")[2] for line in lines if line.startswith("compile-flags:"))
        if not rustle:
            args.append("-Zcodegen-backend=llvm")
        child_env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(args)
        artifacts = []
        _, diagnostics = build(folder, command, child_env,
                               verify=lambda events, _: artifacts.extend(events))
        if rustle:
            check_trace(diagnostics)
        exe, = [Path(event["executable"]) for event in artifacts if event.get("executable")]
        if not exe.is_file() or not exe.resolve().is_relative_to(folder.resolve()):
            raise RuntimeError("Missing auxiliary executable")
        target = dest / Path(child).stem
        target.unlink(missing_ok=True)
        exe.replace(target)
