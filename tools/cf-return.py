"""Emit the x86 GNU IBT/SHSTK properties and protect indirect targets on Rust codegen units."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected CET anchor in {file}: {anchor}")
    path.write_text(text.replace(anchor, new))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-ibt-v1) (rustle-shstk-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if rustle_cet(sess) != 0
        && (jit || !crate::rustle_can_pad(sess)
            || sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu")
    {
        sess.dcx().fatal("CF protection requires x86-64 GNU/Linux AOT code generation");
    }
""")
# The wide entry adapter calls a private body. A tail transfer discards
# that extra return address on the normal stack only.
anchor = "            let helper = rustle_wide_tail(fx, &sig, &wide, &mut values, addr);"
replace("abi/mod.rs", anchor, """            if crate::rustle_cet(fx.tcx.sess) & 2 != 0 {
                fx.tcx.dcx().span_fatal(source_info.span,
                    "wide ABI tail transfers are incompatible with shadow stacks");
            }
""" + anchor)

driver = "driver/aot.rs"
replace(driver, "    merge_asm: bool,", "    merge_asm: bool,\n    cet: u32,")
anchor = "        global_asm_config,"
replace(driver, anchor, anchor + """
        cet: crate::rustle_cet(tcx.sess),""")
anchor = "    for (mono_item, item_data) in mono_items {"
replace(driver, anchor, anchor + """
        if module.cet != 0 {
            let section = match mono_item {
                MonoItem::Fn(i) => tcx.codegen_instance_attrs(i.def).link_section,
                MonoItem::Static(id) => tcx.codegen_fn_attrs(id).link_section,
                MonoItem::GlobalAsm(_) => None,
            };
            if section.is_some_and(|s| s.as_str() == ".note.gnu.property") {
                tcx.dcx().fatal("CF protection reserves .note.gnu.property");
            }
        }""")
replace(driver, "    producer_str: &str,", "    producer_str: &str,\n    cet: u32,")
replace(driver, "            &aot_module.producer,", "            &aot_module.producer,\n            aot_module.cet,")
anchor = "        if let Some(path) = global_asm_object.as_deref() {"
replace(driver, anchor, """        if cet != 0 {
            use object::elf::GNU_PROPERTY_X86_FEATURE_1_AND;
            product.object.add_elf_gnu_property_u32(
                GNU_PROPERTY_X86_FEATURE_1_AND, cet,
            );
        }
""" + anchor)
# The assembler emits part of this same CGU in a separate ELF object.
# Never force the final link property or mark external object files.
anchor = "            let global_asm_object_file = output_filenames.temp_path_ext_for_cgu("
replace(driver, anchor, r'''            if aot_module.cet != 0 {
                aot_module.global_asm.insert_str(0, &format!(
                    ".pushsection .note.gnu.property,\"a\",@note\n.balign 8\n\
                     .long 4,16,5,0x00554e47,0xc0000002,4,{},0\n.popsection\n", aot_module.cet));
            }
''' + anchor)
replace(driver, "rustle_asm_aliases(&mut product.object, path, objcopy, &name)?;",
        "rustle_asm_aliases(&mut product.object, path, objcopy, &name, cet)?;")
replace(driver, "    cgu: &str,\n) -> Result<(), String> {",
        "    cgu: &str,\n    cet: u32,\n) -> Result<(), String> {")
anchor = "    let asm_names: std::collections::BTreeSet<_> = file"
replace(driver, anchor, """    if cet != 0 {
        let id = output.section_id(object::write::StandardSection::GnuProperty);
        let mut notes = file.sections().filter(|s| s.name().ok() == Some(".note.gnu.property"));
        if notes.next().is_none_or(|s| s.kind() != object::SectionKind::Note
            || s.align() != 8 || s.data().ok() != Some(output.section(id).data()))
            || notes.next().is_some()
        {
            return Err("assembly conflicts with the GNU control flow property".into());
        }
    }
""" + anchor)

# Diagnose explicit property directives on the compiler thread, before
# scheduling asynchronous assembly. Check the assembled bytes as well,
# since macro expansion can introduce additional sections.
anchor = "    crate::main_shim::maybe_create_entry_wrapper(tcx, &mut module.module, false, cgu.is_primary());"
replace(driver, anchor, """    if module.cet != 0 {
        crate::check_cet_assembly(tcx.sess, &module.global_asm);
    }
""" + anchor)
anchor = "    let inline_asm = fx.inline_asm;"
replace("base.rs", anchor, anchor + """
    if crate::rustle_cet(tcx.sess) != 0 {
        crate::check_cet_assembly(tcx.sess, &inline_asm);
    }""")
with (src / "lib.rs").open("a") as out:
    out.write(r"""
fn rustle_cet(sess: &Session) -> u32 {
    use rustc_session::config::CFProtection;
    // GNU_PROPERTY_X86_FEATURE_1_AND bits: IBT = 1, SHSTK = 2.
    match sess.opts.unstable_opts.cf_protection {
        CFProtection::None => 0,
        CFProtection::Branch => 1,
        CFProtection::Return => 2,
        CFProtection::Full => 3,
    }
}

fn rustle_ibt(sess: &Session) -> bool {
    rustle_cet(sess) & 1 != 0
}

fn rustle_endbr(sess: &Session) -> &'static str {
    if rustle_ibt(sess) { "endbr64\n" } else { "" }
}

fn check_cet_assembly(sess: &Session, asm: &str) {
    if asm.lines().any(|line| {
        let line = line.trim_start();
        (line.starts_with(".section") || line.starts_with(".pushsection"))
            && line.contains(".note.gnu.property")
    }) {
        sess.dcx().fatal("CF protection reserves .note.gnu.property");
    }
}
""")

# Include allocator shims, the executable entry and private CLIF bodies.
anchor = "    if tcx.sess.opts.unstable_opts.emit_stack_sizes {"
replace(driver, anchor, "    module.ibt = crate::rustle_ibt(tcx.sess);\n" + anchor)
anchor = "&& !matches!(attrs.instrument_fn, Some(rustc_attr_ir::InstrumentFnAttr::Off)),"
replace(driver, anchor, anchor + "\n                    module.module.ibt,")
module = "unwind_module.rs"
replace(module, "    gnu_retain: bool,", "    gnu_retain: bool,\n    pub(crate) ibt: bool,")
replace(module, "gnu_retain: false,", "gnu_retain: false, ibt: false,")
anchor = "        if let Some(pad) = self.entry_pads.get_mut(&func) {"
replace(module, anchor, """        if self.ibt {
            self.entry_pads.entry(func).or_default().ibt = true;
        }
        let mut landings = std::collections::BTreeMap::new();
""" + anchor)
replace(module, "pad.define(&mut self.module, func, ctx, ctrl_plane)?;",
        "pad.define(&mut self.module, func, ctx, ctrl_plane, &mut landings)?;")
replace(module, "self.unwind_context.add_function(&mut self.module, func, ctx);",
        "self.unwind_context.add_function(&mut self.module, func, ctx, &landings);")
replace("debuginfo/unwind.rs", "        context: &Context,",
        "        context: &Context,\n        landings: &std::collections::BTreeMap<u32, u32>,")
if sys.argv[2:] == ["--ohm-1.100.0-18"]:
    # CLIF 0.135 stores final code offsets directly, before the relocation
    # target wrapper was introduced. Map both catch and cleanup entries.
    old = "cranelift_codegen::MachExceptionHandler::Tag(_, dest)"
    replace(module, old, "cranelift_codegen::FinalizedMachExceptionHandler::Tag(_, dest)")
    replace(module, "let target = dest.as_offset();", "let target = *dest;")
    anchor = "FinalizedMachExceptionHandler::Tag(tag, landingpad) => {"
    replace("debuginfo/unwind.rs", anchor, anchor + """
                                    let landingpad = *landings.get(&landingpad).unwrap_or(&landingpad);""")
else:
    replace("debuginfo/unwind.rs", "let landing_pad = u64::from(landingpad.as_offset());",
            """let target = landingpad.as_offset();
                                    let landing_pad = u64::from(*landings.get(&target).unwrap_or(&target));""")

# Generated assembly entry points and inline asm label operands can also
# be reached indirectly. Leave user-provided global and naked asm intact.
for anchor in ('        Self::prologue(&mut generated_asm, self.arch, may_unwind, rsp_cfi);',
               '                        writeln!(generated_asm, ".L{asm_name}_exit_{i}:").unwrap();'):
    pad = " " * (len(anchor) - len(anchor.lstrip()))
    emit = pad + "generated_asm.push_str(crate::rustle_endbr(self.tcx.sess));"
    replace("inline_asm.rs", anchor, emit + "\n" + anchor if "prologue" in anchor else anchor + "\n" + emit)
anchor = r"{name}:\n.att_syntax prefix\n"
path = src / "abi/mod.rs"
text = path.read_text()
if text.count(anchor) != 5 or text.count('fx.inline_asm.push_str(&format!(') != 4:
    raise SystemExit("Unexpected x86 ABI helpers")
for spaces in (4, 12):
    line = " " * spaces + "fx.inline_asm.push_str(&format!("
    text = text.replace("\n" + line, "\n" + " " * spaces
                        + "let endbr = crate::rustle_endbr(fx.tcx.sess);\n" + line)
text = text.replace(anchor, anchor + "{endbr}").replace("{prefix}" + anchor + "{endbr}", "{prefix}" + anchor)
text = text.replace(r"{endbr}{start}\n", r"{start}\n{endbr}")
path.write_text(text)
anchor = '    let name = format!("__rustle_cx16_{:016x}", hash.finish());'
replace("intrinsics/mod.rs", anchor, anchor + "\n    let endbr = crate::rustle_endbr(fx.tcx.sess);")
replace("intrinsics/mod.rs", "{start}\n{prologue}pushq %rbx", "{start}\n{endbr}{prologue}pushq %rbx")
