"""Emit ELF entry pads and Linux XRay sleds, after stack-sizes.py."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected patchable entry anchor in {file}: {anchor}")
    path.write_text(text.replace(anchor, new))


driver = "driver/aot.rs"
module = "unwind_module.rs"
replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-pfe-v1) (rustle-aarch64-pfe-v1) (rustle-rv64-pfe-v1) (rustle-xray-pfe-v1) (rustle-xray-wide-tail-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if jit && sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.never) {
        sess.dcx().fatal("XRay entries require ahead-of-time code generation");
    }
    if sess.opts.unstable_opts.patchable_function_entry != Default::default()
        && (jit || !(rustle_can_pad(sess) || rustle_arm64_pad(sess) || rustle_rv64_pad(sess)
            || crate::toolchain::rustle_bare_binutils(&sess.opts.target_triple.to_string())))
    {
        sess.dcx().fatal("patchable function entries require a supported Linux, bare-metal or NuttX AOT target");
    }
""")
with (src / "lib.rs").open("a") as lib:
    lib.write("""
fn rustle_rv64_pad(sess: &rustc_session::Session) -> bool {
    rustle_linux_rv64(&sess.opts.target_triple.to_string())
}

fn rustle_arm64_pad(sess: &rustc_session::Session) -> bool {
    rustle_linux_arm64(&sess.opts.target_triple.to_string())
}

// Keep FENTRY, CET and other x86-only options behind the existing guard.
fn rustle_can_pad(sess: &rustc_session::Session) -> bool {
    sess.target.arch == rustc_target::spec::Arch::X86_64
        && sess.target.os == rustc_target::spec::Os::Linux
        && sess.target.env == rustc_target::spec::Env::Gnu
        && sess.target.pointer_width == 64
}
""")

anchor = "    if tcx.codegen_instance_attrs(instance.def).flags.contains(CodegenFnAttrFlags::NAKED) {"
replace("driver/jit.rs", anchor, """    if tcx.codegen_instance_attrs(instance.def).patchable_function_entry.is_some() {
        tcx.dcx().span_fatal(tcx.def_span(instance.def_id()),
                             "patchable function entries require ahead-of-time code generation");
    }
""" + anchor)

with (src / module).open("a") as out:
    out.write("\n" + Path(__file__).with_suffix(".rs").read_text())
anchor = "    gnu_retain: bool,"
replace(module, anchor, anchor + """
    pub(crate) entry_pads: rustc_data_structures::fx::FxHashMap<FuncId, EntryPad>,""")
replace(module, "gnu_retain: false,", "gnu_retain: false, entry_pads: Default::default(),")
replace("base.rs", "    func_id: FuncId,", "    pub(crate) func_id: FuncId,")
replace(driver, "                let flags = tcx.codegen_instance_attrs(instance.def).flags;",
        """                let attrs = tcx.codegen_instance_attrs(instance.def);
                let flags = attrs.flags;""")

# Wide vectors and x87 returns have a public assembly entry in front of a
# private CLIF body. Publish a single record for the address callers use.
anchor = "                if let Some(body) = crate::abi::wide_body(tcx, instance) {"
replace(driver, anchor, """                let xray = tcx.sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.never)
                    && !matches!(attrs.instrument_fn, Some(rustc_attr_ir::InstrumentFnAttr::Off));
                let filter = tcx.sess.opts.unstable_opts.instrument_xray.as_ref()
                    .filter(|x| xray && !x.always
                        && !matches!(attrs.instrument_fn, Some(rustc_attr_ir::InstrumentFnAttr::On)))
                    .map(|x| (x.instruction_threshold.unwrap_or(200), x.ignore_loops));
                let mut entry_pad = crate::unwind_module::EntryPad::new(
                    &tcx.sess.opts.unstable_opts.patchable_function_entry,
                    attrs.patchable_function_entry,
                    xray && tcx.sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.skip_entry),
                    xray && tcx.sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.skip_exit),
                    filter,
                    matches!(tcx.sess.opts.unstable_opts.instrument_mcount,
                             rustc_session::config::InstrumentMcount::Fentry(_))
                        && !matches!(attrs.instrument_fn, Some(rustc_attr_ir::InstrumentFnAttr::Off)),
                );
                let arm64 = crate::rustle_arm64_pad(tcx.sess);
                // Share only native NOP and alignment handling. XRay and
                // FENTRY still need their original platform runtimes.
                let bare = !xray
                    && !matches!(tcx.sess.opts.unstable_opts.instrument_mcount,
                        rustc_session::config::InstrumentMcount::Fentry(_))
                    && crate::toolchain::rustle_bare_binutils(&tcx.sess.opts.target_triple.to_string());
                let arm64 = arm64 || (bare && tcx.sess.target.arch == rustc_target::spec::Arch::AArch64);
                let rv64 = crate::rustle_rv64_pad(tcx.sess)
                    || (bare && tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64);
                if entry_pad.is_some() && !arm64 && !rv64 && !crate::rustle_can_pad(tcx.sess) {
                    tcx.dcx().fatal("patchable entries or instrumentation unsupported for this target");
                }
                if let Some(align) = attrs.alignment
                    && align.bytes() > 1 && (arm64 || rv64 || crate::rustle_can_pad(tcx.sess))
                {
                    entry_pad.get_or_insert_with(Default::default).alignment = align.bytes() as u32;
                }
                if arm64 && let Some(pad) = &mut entry_pad {
                    pad.arm64 = true;
                }
                if rv64 && let Some(pad) = &mut entry_pad {
                    pad.rv64_width = if tcx.sess.internal_target_features
                        .contains(&rustc_span::Symbol::intern("zca")) { 2 } else { 4 };
                }
""" + anchor)
anchor = "                    module.global_asm.push_str(&crate::abi::wide_entry(tcx, instance, &body, linkage));"
replace(driver, anchor, """                    let untraced = entry_pad.as_ref().filter(|_| filter.is_some()).map(|pad| pad.untraced());
                    let wrapper = crate::abi::wide_entry(tcx, instance, &body, linkage, entry_pad.take());
                    if let Some(filter) = filter {
                        let plain = crate::abi::wide_entry(tcx, instance, &body, linkage, untraced);
                        entry_pad = Some(crate::unwind_module::EntryPad::deferred(filter, wrapper, plain));
                    } else {
                        module.global_asm.push_str(&wrapper);
                    }""")
anchor = "        for codegened_func in aot_module.codegened_functions {"
replace(driver, anchor, anchor + """
            let compiled_id = codegened_func.func_id;
            let wrapper_offset = aot_module.global_asm.len();""")
anchor = "                codegened_func,\n            );"
replace(driver, anchor, anchor + """
            if let Some(wrapper) = aot_module.module.entry_pads.get_mut(&compiled_id)
                .and_then(|pad| pad.take_wrapper())
            {
                // The wide tail helper tests for the public exit label.
                // Place deferred wrappers before their own helper assembly.
                aot_module.global_asm.insert_str(wrapper_offset, &wrapper);
            }""")
anchor = "                module.codegened_functions.push(codegened_function);"
replace(driver, anchor, """                if let Some(pad) = entry_pad {
                    module.module.entry_pads.insert(codegened_function.func_id, pad);
                }
""" + anchor)
anchor = "    body: &str,\n    linkage: Linkage,"
replace("abi/mod.rs", anchor, anchor + "\n    entry_pad: Option<crate::unwind_module::EntryPad>,")
anchor = "    let frame = rustle_frame(body, plan.stack, align.max(64), offset, cfi);"
replace("abi/mod.rs", anchor, anchor + """
    let (prefix, entry) = entry_pad.map(|pad| pad.assembly(body)).unwrap_or_default();""")
replace("abi/mod.rs", r"{name}:\n.att_syntax prefix\n{start}\n{frame}\n{setup}",
        r"{prefix}{name}:\n.att_syntax prefix\n{start}\n{entry}{frame}\n{setup}")

anchor = "        self.module.define_function_with_control_plane(func, ctx, ctrl_plane)?;"
replace(module, anchor, """        if let Some(pad) = self.entry_pads.get_mut(&func) {
            pad.define(&mut self.module, func, ctx, ctrl_plane)?;
        } else {
    """ + anchor + """
        }""")
anchor = "        self.unwind_context.emit(&mut product);"
replace(module, anchor, """        for (&id, pad) in &self.entry_pads {
            let symbol = product.function_symbol(id);
            let f = product.object.symbol_mut(symbol);
            f.value += u64::from(pad.body);
            f.size -= u64::from(pad.body);
        }
""" + anchor)
# Resolve unwind and source information against the unpadded CLIF body.
replace(module, "pub(crate) fn finish(self) -> ObjectProduct {",
        "pub(crate) fn finish(self) -> (ObjectProduct, rustc_data_structures::fx::FxHashMap<FuncId, EntryPad>) {")
replace(module, "        product\n    }", "        (product, self.entry_pads)\n    }")
replace(driver, "    let mut product = module.finish();", """    let (mut product, entry_pads) = module.finish();
    let stack_sizes = stack_sizes || !entry_pads.is_empty();""")
anchor = "        debug.emit(&mut product);\n    }"
replace(driver, anchor, anchor + """
    for (id, pad) in entry_pads {
        pad.publish(&mut product, id);
    }
""")
# Patch records need SHF_WRITE and SHF_ALLOC in addition to SHF_LINK_ORDER.
replace(driver, '        if section.name_bytes()? != b".stack_sizes" {', '''
        let patch = matches!(section.flags(), object::SectionFlags::Elf { sh_flags, .. }
                             if sh_flags.contains(elf::SHF_LINK_ORDER));
        if !patch && section.name_bytes()? != b".stack_sizes" {''')
replace(driver, "links.push((offset, u32::try_from(target.0)?));",
        "links.push((offset, u32::try_from(target.0)?, patch));")
replace(driver, "for (offset, target) in links {", "for (offset, target, patch) in links {")
replace(driver, "        bytes[flags..flags + 8].copy_from_slice(&0x80u64.to_le_bytes());",
        "        if !patch { bytes[flags..flags + 8].copy_from_slice(&0x80u64.to_le_bytes()); }")
