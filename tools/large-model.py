"""Use absolute x86-64 and AArch64 references for static large-model AOT objects."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected large-model anchor in {path.name}")
    path.write_text(text.replace(old, new))


driver = src / "driver/aot.rs"
wrapper = src / "unwind_module.rs"
anchor = "    let mut module = UnwindModule::new("
replace(driver, anchor, """    #[allow(rustc::bad_opt_access)]
    let large = tcx.sess.opts.cg.code_model == Some(rustc_target::spec::CodeModel::Large)
        && matches!(tcx.sess.opts.target_triple.to_string().as_str(),
            "x86_64-unknown-linux-gnu" | "aarch64-unknown-linux-gnu");
""" + anchor)
# The normal signed 32-bit FDE address cannot reach a distant function.
end = "        }, true);" if "        }, true);" in driver.read_text() else "        true,\n    );"
replace(driver, end + "\n\n    module.ibt =", end.replace("true", "!large")
        + "\n    module.rustle_large = large;\n\n    module.ibt =")
replace(wrapper, "    pub(crate) module: T,", "    pub(crate) module: T,\n    pub(crate) rustle_large: bool,")
replace(wrapper, "UnwindModule { module, unwind_context,", "UnwindModule { module, rustle_large: false, unwind_context,")
# Do this immediately before emission, including after LTO and for generated
# functions such as the C main shim that never pass through MIR lowering.
anchor = "        let mut landings = std::collections::BTreeMap::new();"
replace(wrapper, anchor, """        if self.rustle_large {
            for (_, reference) in ctx.func.dfg.ext_funcs.iter_mut() {
                reference.colocated = false;
            }
            for (_, value) in ctx.func.global_values.iter_mut() {
                if let cranelift_codegen::ir::GlobalValueData::Symbol { colocated, tls: false, .. } = value {
                    *colocated = false;
                }
            }
        }
""" + anchor)
