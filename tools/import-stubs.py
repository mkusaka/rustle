"""Supply Windows dllimport cells for COFF static definitions in Rust rlibs."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/constant.rs"
text = path.read_text()
anchor = "        module.define_data(data_id, &data).unwrap();"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Windows import cell anchor")
path.write_text(text.replace(anchor, anchor + """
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
            let id = module.declare_data(&name, linkage, true, false).unwrap();
            let mut cell = DataDescription::new();
            cell.set_align(8);
            cell.define(vec![0; 8].into_boxed_slice());
            let target = module.declare_data_in_data(data_id, &mut cell);
            cell.write_data_addr(0, target, 0);
            module.define_data(id, &cell).unwrap_or_else(|err| tcx.dcx().fatal(err.to_string()));
        }"""))
