"""Keep optimization-only definitions out of AOT objects and preserve weak TLS cells."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected linkage anchor in {file}")
    path.write_text(text.replace(anchor, new))


# Keep upstream MIR available for inlining. Any surviving reference must
# resolve outside the CGU, so omit the body before Cranelift predeclaration.
replace("driver/aot.rs", "    let mono_items = cgu.items_in_deterministic_order(tcx);", """
    let mut mono_items = cgu.items_in_deterministic_order(tcx);
    mono_items.retain(|(item, data)| match data.linkage {
        RLinkage::AvailableExternally => false,
        RLinkage::ExternalWeak => tcx.dcx().span_fatal(
            tcx.def_span(item.def_id()),
            "extern_weak requires a foreign declaration. Use weak for a definition.",
        ),
        _ => true,
    });""")

# For extern { #[thread_local] #[linkage] static ... } the nullable
# pointer cell belongs in TLS. Its initializer is an ordinary absolute
# reference to an optional symbol, which may be absent at runtime.
replace("constant.rs", """        let data_id = match module.declare_data(
            symbol_name,
            linkage,
            false,
            attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL),
        ) {""", """        let data_id = match module.declare_data(symbol_name, linkage, false, false) {""")
replace("constant.rs",
        "        let ref_data_id = module.declare_data(&ref_name, Linkage::Local, false, false).unwrap();",
        """        let tls = attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL);
        let ref_data_id = module.declare_data(&ref_name, Linkage::Local, false, tls).unwrap();""")

# An extern_weak Option<fn> references a function, even when the pointer
# lives in TLS. Registering data would collide with a declaration of that
# function in the same CGU. Keep the pinned compiler's ABI classification.
attrs = "rustc_attr_ir" if "rustc_attr_ir::Linkage::ExternalWeak" in (
    src / "constant.rs").read_text() else "rustc_hir::attrs"
replace("abi/mod.rs", "fn clif_sig_from_fn_abi<'tcx>(", "pub(crate) fn clif_sig_from_fn_abi<'tcx>(")
replace("constant.rs", """        let data_id = match module.declare_data(symbol_name, linkage, false, false) {
            Ok(data_id) => data_id,
            Err(ModuleError::IncompatibleDeclaration(_)) => tcx.dcx().fatal(format!(
                "attempt to declare `{symbol_name}` as static, but it was already declared as function"
            )),
            Err(err) => Err::<_, _>(err).unwrap(),
        };""", """        let target = if import_linkage == ATTRS::Linkage::ExternalWeak
            && matches!(tcx.sess.opts.target_triple.to_string().as_str(),
                "x86_64-unknown-linux-gnu"
                    | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                    | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl")
            && let ty::Adt(adt, args) = ty.kind()
            && tcx.is_lang_item(adt.did(), ATTRS::lang_items::LangItem::Option)
            && let ty::FnPtr(sig, header) = args.type_at(0).kind()
        {
            use rustc_middle::ty::layout::FnAbiOf;
            let abi = FullyMonomorphizedLayoutCx(tcx)
                .fn_abi_of_fn_ptr(sig.with(*header), ty::List::empty());
            let sig = crate::abi::clif_sig_from_fn_abi(tcx, module.target_config().default_call_conv, abi);
            module.declare_function(symbol_name, linkage, &sig).map(FuncOrDataId::Func)
        } else {
            module.declare_data(symbol_name, linkage, false, false).map(FuncOrDataId::Data)
        }.unwrap_or_else(|err| tcx.dcx().span_fatal(tcx.def_span(def_id), format!(
            "cannot declare linked symbol {symbol_name}: {err}"
        )));""".replace("ATTRS", attrs))
replace("constant.rs", """        let data_gv = module.declare_data_in_data(data_id, &mut data);
        data.define(std::iter::repeat_n(0, pointer_ty(tcx).bytes() as usize).collect());
        data.write_data_addr(0, data_gv, 0);""", """        data.define(std::iter::repeat_n(0, pointer_ty(tcx).bytes() as usize).collect());
        match target {
            FuncOrDataId::Func(id) => {
                let target = module.declare_func_in_data(id, &mut data);
                data.write_function_addr(0, target);
            }
            FuncOrDataId::Data(id) => {
                let target = module.declare_data_in_data(id, &mut data);
                data.write_data_addr(0, target, 0);
            }
        }""")
