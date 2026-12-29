"""Emit the x86 GNU SHSTK input property on Rust codegen units."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected shadow stack anchor in {file}: {anchor}")
    path.write_text(text.replace(anchor, new))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-shstk-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if sess.opts.unstable_opts.cf_protection == rustc_session::config::CFProtection::Return
        && (jit || !crate::rustle_can_pad(sess)
            || sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu")
    {
        sess.dcx().fatal("shadow stack support requires x86-64 GNU/Linux AOT code generation");
    }
""")
# The wide entry adapter calls a private body. A tail transfer discards
# that extra return address on the normal stack only.
anchor = "            let helper = rustle_wide_tail(fx, &sig, &wide, &mut values, addr);"
replace("abi/mod.rs", anchor, """            if fx.tcx.sess.opts.unstable_opts.cf_protection
                == rustc_session::config::CFProtection::Return
            {
                fx.tcx.dcx().span_fatal(source_info.span,
                    "wide ABI tail transfers are incompatible with shadow stacks");
            }
""" + anchor)

driver = "driver/aot.rs"
replace(driver, "    merge_asm: bool,", "    merge_asm: bool,\n    shstk: bool,")
anchor = "        global_asm_config,"
replace(driver, anchor, anchor + """
        shstk: tcx.sess.opts.unstable_opts.cf_protection == rustc_session::config::CFProtection::Return,""")
anchor = "    for (mono_item, item_data) in mono_items {"
replace(driver, anchor, anchor + """
        if module.shstk {
            let section = match mono_item {
                MonoItem::Fn(i) => tcx.codegen_instance_attrs(i.def).link_section,
                MonoItem::Static(id) => tcx.codegen_fn_attrs(id).link_section,
                MonoItem::GlobalAsm(_) => None,
            };
            if section.is_some_and(|s| s.as_str() == ".note.gnu.property") {
                tcx.dcx().fatal("shadow stack mode reserves .note.gnu.property");
            }
        }""")
replace(driver, "    producer_str: &str,", "    producer_str: &str,\n    shstk: bool,")
replace(driver, "            &aot_module.producer,", "            &aot_module.producer,\n            aot_module.shstk,")
anchor = "        if let Some(path) = global_asm_object.as_deref() {"
replace(driver, anchor, """        if shstk {
            use object::elf::{GNU_PROPERTY_X86_FEATURE_1_AND, GNU_PROPERTY_X86_FEATURE_1_SHSTK};
            product.object.add_elf_gnu_property_u32(
                GNU_PROPERTY_X86_FEATURE_1_AND, GNU_PROPERTY_X86_FEATURE_1_SHSTK,
            );
        }
""" + anchor)
# The assembler emits part of this same CGU in a separate ELF object.
# Never force the final link property or mark external object files.
anchor = "            let global_asm_object_file = output_filenames.temp_path_ext_for_cgu("
replace(driver, anchor, r'''            if aot_module.shstk {
                aot_module.global_asm.insert_str(0,
                    ".pushsection .note.gnu.property,\"a\",@note\n.balign 8\n\
                     .long 4,16,5,0x00554e47,0xc0000002,4,2,0\n.popsection\n");
            }
''' + anchor)
replace(driver, "rustle_asm_aliases(&mut product.object, path, &name)?;",
        "rustle_asm_aliases(&mut product.object, path, &name, shstk)?;")
replace(driver, "    cgu: &str,\n) -> Result<(), String> {",
        "    cgu: &str,\n    shstk: bool,\n) -> Result<(), String> {")
anchor = "    let asm_names: std::collections::BTreeSet<_> = file"
replace(driver, anchor, """    if shstk {
        let id = output.section_id(object::write::StandardSection::GnuProperty);
        let mut notes = file.sections().filter(|s| s.name().ok() == Some(".note.gnu.property"));
        if notes.next().is_none_or(|s| s.kind() != object::SectionKind::Note
            || s.align() != 8 || s.data().ok() != Some(output.section(id).data()))
            || notes.next().is_some()
        {
            return Err("assembly conflicts with the GNU shadow stack property".into());
        }
    }
""" + anchor)

# Diagnose explicit property directives on the compiler thread, before
# scheduling asynchronous assembly. Check the assembled bytes as well,
# since macro expansion can introduce additional sections.
anchor = "    crate::main_shim::maybe_create_entry_wrapper(tcx, &mut module.module, false, cgu.is_primary());"
replace(driver, anchor, """    if module.shstk {
        crate::check_shstk_assembly(tcx.sess, &module.global_asm);
    }
""" + anchor)
anchor = "    let inline_asm = fx.inline_asm;"
replace("base.rs", anchor, anchor + """
    if tcx.sess.opts.unstable_opts.cf_protection == rustc_session::config::CFProtection::Return {
        crate::check_shstk_assembly(tcx.sess, &inline_asm);
    }""")
with (src / "lib.rs").open("a") as out:
    out.write("""
fn check_shstk_assembly(sess: &Session, asm: &str) {
    if asm.lines().any(|line| {
        let line = line.trim_start();
        (line.starts_with(".section") || line.starts_with(".pushsection"))
            && line.contains(".note.gnu.property")
    }) {
        sess.dcx().fatal("shadow stack mode reserves .note.gnu.property");
    }
}
""")
