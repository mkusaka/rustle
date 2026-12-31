"""Preserve #[link_section] on ELF, COFF and Mach-O functions."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected function section anchor in {file}: {anchor}")
    path.write_text(text.replace(anchor, new))


with (src / "lib.rs").open("a") as lib:
    lib.write("""
fn rustle_named_elf(sess: &rustc_session::Session) -> bool {
    rustle_can_pad(sess) || rustle_arm64_pad(sess)
}
""")

driver = "driver/aot.rs"
module = "unwind_module.rs"
replace(driver, "fn make_module(tcx: TyCtxt<'_>, cgu_name: &str)",
        "fn make_module(tcx: TyCtxt<'_>, cgu_name: &str, named: bool)")
replace(driver, "make_module(tcx, module_name)", "make_module(tcx, module_name, false)")
replace(driver, "    let mut module = make_module(tcx, cgu_name.as_str());", """
    let named = crate::rustle_named_elf(tcx.sess)
        && !tcx.sess.opts.unstable_opts.function_sections.unwrap_or(tcx.sess.target.function_sections)
        && mono_items.iter().any(|(item, _)| matches!(item, MonoItem::Fn(instance)
                if !matches!(instance.def, rustc_middle::ty::InstanceKind::Shim(
                    rustc_middle::ty::ShimKind::ThreadLocal(_)))
                && tcx.codegen_instance_attrs(instance.def).link_section.is_some()));
    let mut module = make_module(tcx, cgu_name.as_str(), named);""")
replace(driver, "        tcx.sess.opts.unstable_opts.function_sections.unwrap_or(default_function_sections),",
        "        named || tcx.sess.opts.unstable_opts.function_sections.unwrap_or(default_function_sections),")
anchor = "    gnu_retain: bool,"
replace(module, anchor, anchor + """
    pub(crate) function_sections: rustc_data_structures::fx::FxHashMap<String, String>,""")
replace(module, "gnu_retain: false,", "gnu_retain: false, function_sections: Default::default(),")
anchor = "                if let Some(body) = crate::abi::wide_body(tcx, instance) {"
replace(driver, anchor, """                let wide = crate::abi::wide_body(tcx, instance);
                // TLS accessors inherit the static's attributes, but its section holds data.
                if let Some(section) = attrs.link_section
                    && !matches!(instance.def, rustc_middle::ty::InstanceKind::Shim(
                        rustc_middle::ty::ShimKind::ThreadLocal(_)))
                {
                    let name = section.as_str();
                    if name.is_empty() || name.contains('\\0') {
                        tcx.dcx().fatal("invalid function section name");
                    }
                    let symbol = wide.as_deref().unwrap_or_else(|| tcx.symbol_name(instance).name);
                    if crate::rustle_named_elf(tcx.sess) {
                        module.module.function_sections.insert(symbol.to_owned(), name.to_owned());
                    } else {
                        let object = &mut module.module.module;
                        object.rustle_text_function(symbol, name)
                            .unwrap_or_else(|err| tcx.dcx().fatal(err.to_string()));
                        if tcx.sess.target.is_like_windows && wide.is_some() {
                            let public = tcx.symbol_name(instance).name;
                            object.rustle_text_function(public, name)
                                .unwrap_or_else(|err| tcx.dcx().fatal(err.to_string()));
                        }
                    }
                }
                if let Some(body) = wide {""")
anchor = "    let stack_sizes = module.stack_sizes.is_some();"
replace(driver, anchor, """    let mut module = module;
    let function_sections = std::mem::take(&mut module.function_sections);
""" + anchor)
anchor = "fn emit_module("
replace(driver, anchor, Path(__file__).with_suffix(".rs").read_text() + "\n" + anchor)
replace(driver, "    if stack_sizes {", "    if stack_sizes || !function_sections.is_empty() {")
anchor = "        rustle_link_stack_sizes(&mut bytes).map_err(|err| err.to_string())?;"
replace(driver, anchor, """        if stack_sizes {
            rustle_link_stack_sizes(&mut bytes).map_err(|err| err.to_string())?;
        }
        if !function_sections.is_empty() {
            rustle_name_functions(&mut bytes, function_sections).map_err(|err| err.to_string())?;
        }""")
anchor = "    let (prefix, entry) = entry_pad.map(|pad| pad.assembly(body)).unwrap_or_default();"
replace("abi/mod.rs", anchor, anchor + """
    let section = tcx.codegen_instance_attrs(instance.def).link_section
        .map(|name| format!("{:?}", name.as_str()))
        .unwrap_or_else(|| format!(".text.{body}.entry"));""")
replace("abi/mod.rs", ".pushsection .text.{body}.entry,", ".pushsection {section},")

# Data shared by unrelated statics otherwise keeps dead function pointers
# and their undefined references alive through the linker's section GC.
anchor = "    builder.per_function_section("
replace(driver, anchor, """    if crate::rustle_named_elf(tcx.sess)
        || crate::rustle_rv64_pad(tcx.sess)
        || crate::toolchain::rustle_bare_binutils(&tcx.sess.opts.target_triple.to_string())
    {
        builder.per_data_object_section(
            tcx.sess.opts.unstable_opts.function_sections.unwrap_or(default_function_sections),
        );
    }
""" + anchor)
