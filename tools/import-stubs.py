"""Supply Windows dllimport cells for COFF static definitions in Rust rlibs."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/constant.rs"
text = path.read_text()
anchor = "        module.define_data(data_id, &data).unwrap();"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Windows import cell anchor")
path.write_text(text.replace(anchor, """        module.define_data(data_id, &data)
            .unwrap_or_else(|err| tcx.dcx().fatal(err.to_string()));
        // A Rust consumer may lower a reference to an rlib's public
        // static as dllimport. COFF linkers can synthesize import thunks
        // for functions but a data reference needs a real address cell.
        #[allow(rustc::bad_opt_access)]
        if tcx.sess.target.is_like_windows
            && (tcx.crate_types().contains(&rustc_structures::CrateType::Rlib)
                || tcx.sess.lto() == rustc_session::config::Lto::Thin)
            && !tcx.sess.opts.cg.linker_plugin_lto.enabled()
            && let TodoItem::Static(def_id) = todo_item
            && let linkage @ (Linkage::Export | Linkage::Preemptible) =
                crate::linkage::get_static_linkage(tcx, def_id)
            && let Some(name) = &module.declarations().get_data_decl(data_id).name
            && !name.starts_with("__llvm_profile_")
        {
            let name = format!("__imp_{name}");
            let id = module.declare_data(&name, linkage, true, false)
                .unwrap_or_else(|err| tcx.dcx().fatal(err.to_string()));
            let mut cell = DataDescription::new();
            cell.set_align(8);
            cell.define(vec![0; 8].into_boxed_slice());
            let target = module.declare_data_in_data(data_id, &mut cell);
            cell.write_data_addr(0, target, 0);
            module.define_data(id, &cell).unwrap_or_else(|err| tcx.dcx().fatal(err.to_string()));
        }"""))

# The address of an imported variable must be loaded from its cell
# before adding the MIR constant's byte offset. A direct reference to
# the variable cannot be satisfied by a DLL data import library.
text = path.read_text()
anchor = """                    GlobalAlloc::Static(def_id) => {
                        assert!(fx.tcx.is_static(def_id));"""
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Windows dllimport access anchor")
path.write_text(text.replace(anchor, """                    GlobalAlloc::Static(def_id) if rustle_dllimport(fx.tcx, def_id) => {
                        let instance = Instance::mono(fx.tcx, def_id);
                        rustle_import_address(fx, instance)
                    }
""" + anchor) + """
#[allow(rustc::bad_opt_access)]
fn rustle_dllimport(tcx: TyCtxt<'_>, def_id: DefId) -> bool {
    if !tcx.sess.target.is_like_windows {
        return false;
    }
    let attrs = tcx.codegen_fn_attrs(def_id);
    if attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL) || attrs.import_linkage.is_some() {
        return false;
    }
    if tcx.native_library(def_id).is_some_and(|lib| lib.kind.is_dllimport()) {
        return true;
    }
    // Upstream Rust definitions use the same cell in an rlib or a DLL.
    // Honor direct access and local codegen decisions made by rustc.
    !def_id.is_local()
        && (!tcx.is_foreign_item(def_id)
            || attrs.flags.contains(CodegenFnAttrFlags::EXTERNALLY_IMPLEMENTABLE_ITEM))
        && !tcx.sess.direct_access_external_data().unwrap_or(
            tcx.sess.relocation_model() == rustc_target::spec::RelocModel::Static)
        && !tcx.sess.opts.cg.linker_plugin_lto.enabled()
        && !tcx.is_codegened_item(def_id)
}

fn rustle_import_address<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    instance: Instance<'tcx>,
) -> Value {
    let name = format!("__imp_{}", crate::abi::vectorcall_symbol(fx.tcx, instance).name);
    let cell = fx.module.declare_data(&name, Linkage::Import, false, false)
        .unwrap_or_else(|err| fx.tcx.dcx().fatal(err.to_string()));
    let id = fx.module.declare_data_in_func(cell, fx.bcx.func);
    let address = fx.bcx.ins().symbol_value(fx.pointer_type, id);
    fx.bcx.ins().load(fx.pointer_type, MemFlagsData::trusted(), address, 0)
}

pub(crate) fn rustle_fn_address<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    instance: Instance<'tcx>,
) -> Value {
    use rustc_target::spec::Env;
    // An import thunk is callable but has a different address from the
    // function exported by the provider. Match rustc's MinGW exception.
    if fx.tcx.sess.target.is_like_windows
        && !matches!(fx.tcx.sess.target.env, Env::Gnu | Env::Uclibc)
        && matches!(instance.def, ty::InstanceKind::Item(_))
        && fx.tcx.is_foreign_item(instance.def_id())
        && fx.tcx.native_library(instance.def_id()).is_some_and(|lib| lib.kind.is_dllimport())
    {
        return rustle_import_address(fx, instance);
    }
    let func = fx.get_function_ref(instance);
    fx.bcx.ins().func_addr(fx.pointer_type, func)
}
""")

# Reification can survive as a MIR cast or be folded into a constant.
text = path.read_text()
anchor = """                        let func_id = crate::abi::import_function(fx.tcx, fx.module, instance);
                        let local_func_id = fx.module.declare_func_in_func(func_id, fx.bcx.func);
                        fx.bcx.ins().func_addr(fx.pointer_type, local_func_id)"""
if text.count(anchor) != 1:
    raise SystemExit("Unexpected function address constant")
path.write_text(text.replace(anchor, "                        rustle_fn_address(fx, instance)"))

path = path.with_name("base.rs")
text = path.read_text()
start = """                            let func_ref = fx.get_function_ref(
                                Instance::resolve_for_fn_ptr("""
end = """                                .unwrap(),
                            );
                            let func_addr = fx.bcx.ins().func_addr(fx.pointer_type, func_ref);"""
if text.count(start) != 1 or text.count(end) != 1:
    raise SystemExit("Unexpected function address cast")
path.write_text(text.replace(start, "                            let instance = Instance::resolve_for_fn_ptr(")
                .replace(end, """                                .unwrap();
                            let func_addr = crate::constant::rustle_fn_address(fx, instance);"""))
