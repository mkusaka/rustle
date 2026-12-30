"""Apply rustc's unwind table policy to non-unwinding AOT functions."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def change(name, anchor, replacement):
    path = src / name
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected unwind table anchor in {name}")
    path.write_text(text.replace(anchor, replacement))


change("base.rs", "    pub(crate) func_id: FuncId,", """    pub(crate) func_id: FuncId,
    pub(crate) omit_table: bool,""")
change("base.rs", "CodegenedFunction { symbol_name, func_id, func,", """CodegenedFunction {
        omit_table: !tcx.sess.must_emit_unwind_tables() && !fn_abi.can_unwind,
        symbol_name, func_id, func,""")
change("driver/aot.rs", "                module.codegened_functions.push(codegened_function);", """
                if codegened_function.omit_table {
                    module.module.omit_tables.insert(codegened_function.func_id);
                }
                module.codegened_functions.push(codegened_function);""")
change("unwind_module.rs", "    unwind_context: UnwindContext,", """    unwind_context: UnwindContext,
    pub(crate) omit_tables: rustc_data_structures::fx::FxHashSet<FuncId>,""")
change("unwind_module.rs", "named_data: Vec::new()", "named_data: Vec::new(), omit_tables: Default::default()")
anchor = "        self.unwind_context.add_function(&mut self.module, func, ctx, &landings);"
change("unwind_module.rs", anchor, """
        // A nounwind ABI can still catch exceptions internally or abort if one
        // reaches its boundary. Preserve such frames and their LSDA entries.
        if !self.omit_tables.remove(&func)
            || ctx.compiled_code().unwrap().buffer.call_sites()
                .any(|site| !site.exception_handlers.is_empty())
        {
            if let Some(pad) = self.entry_pads.get(&func) {
                let size = pad.public_entry_size();
                if size > 0 {
                    self.unwind_context.add_entry(func, size);
                }
            }
            self.unwind_context.add_function(&mut self.module, func, ctx, &landings);
        }""")

# The body FDE, line program and LSDA all use the original CLIF address.
# An interrupted entry or a stack trace from __fentry__ needs the interval
# before that address, with the ABI's initial CFA rule and no personality.
with (src / "debuginfo/unwind.rs").open("a") as out:
    out.write("""
impl UnwindContext {
    pub(crate) fn add_entry(&mut self, func: FuncId, size: u32) {
        // eh-personality.py reserves this CIE for plain frames and
        // selects absolute addresses in the static large code model.
        let Some(cie) = self.cie_id else { return };
        let Address::Symbol { symbol, .. } = address_for_func(func) else { unreachable!() };
        let entry = Address::Symbol { symbol, addend: -i64::from(size) };
        self.frame_table.add_fde(cie, gimli::write::FrameDescriptionEntry::new(entry, size));
    }
}
""")

# Windows ARM64 uses PE runtime function records instead of DWARF FDEs.
file = "debuginfo/unwind.rs"
change(file, "pub(crate) struct UnwindContext {", """pub(crate) struct UnwindContext {
    winarm64: Vec<(FuncId, Vec<u8>)>,""")
change(file, "            frame_table,\n            cie_id,", """            frame_table,
            winarm64: Vec::new(),
            cie_id,""")
change(file, "            UnwindInfo::WindowsX64(_) | UnwindInfo::WindowsArm64(_) => {", """
            UnwindInfo::WindowsArm64(info) => {
                let code = context.compiled_code().unwrap();
                if let Some(record) = info.rustle_xdata(&code.buffer.rustle_winarm64_ranges) {
                    self.winarm64.push((func_id, record));
                }
            }
            UnwindInfo::WindowsX64(_) => {""")
anchor = "    pub(crate) fn emit(self, product: &mut ObjectProduct) {"
change(file, anchor, anchor + """
        rustle_emit_winarm64(product, self.winarm64);""")
with (src / file).open("a") as out:
    out.write("\n" + Path(__file__).with_name("winarm64-object.rs").read_text())

path = "debuginfo/unwind.rs"
change(path, "pub(crate) struct UnwindContext {", """pub(crate) struct UnwindContext {
    win64: Vec<(FuncId, u32, Vec<u8>)>,""")
change(path, "        UnwindContext {\n            endian,", """        UnwindContext {
            win64: Vec::new(),
            endian,""")
anchor = "            UnwindInfo::WindowsX64(_) => {"
change(path, anchor, """            UnwindInfo::WindowsX64(info) => {
                // Windows frame metadata only. A language-specific exception
                // handler and its scope table require separate lowering.
                let code = &context.compiled_code().unwrap().buffer;
                if module.isa().triple().binary_format == target_lexicon::BinaryFormat::Coff
                    && code.call_sites().all(|site| site.exception_handlers.is_empty())
                    && let Some(frame) = code.frame_layout()
                    && (frame.frame_to_fp_offset <= 240
                        || matches!(context.func.signature.call_conv,
                            cranelift_codegen::isa::CallConv::WindowsFastcall
                            | cranelift_codegen::isa::CallConv::SystemV))
                {
                    let mut raw = vec![0; info.emit_size()];
                    info.emit(&mut raw);
                    if let Some(record) = win64_frame(code.data(), frame.frame_to_fp_offset, &raw) {
                        self.win64.push((func_id, code.data().len() as u32, record));
                    }
                }
""")
anchor = "    pub(crate) fn emit(self, product: &mut ObjectProduct) {"
change(path, anchor, anchor + """
        if !self.win64.is_empty() {
            emit_win64_frames(product, self.win64);
        }""")
with (src / path).open("a") as out:
    out.write("\n" + Path(__file__).with_name("win64-frame.rs").read_text())

# Native Windows uses an outline check before reserving a large frame.
# The platform helper probes pages without changing the caller's RSP.
anchor = '        flags_builder.set("probestack_strategy", "inline").unwrap();'
change("lib.rs", anchor, """
        let outline = !jit && rustle_win64_probe(sess).is_some();
        flags_builder.set("probestack_strategy", if outline { "outline" } else { "inline" }).unwrap();""")
with (src / "lib.rs").open("a") as out:
    out.write("""
fn rustle_win64_probe(sess: &rustc_session::Session) -> Option<&'static str> {
    match sess.opts.target_triple.to_string().as_str() {
        "x86_64-pc-windows-msvc" | "x86_64-win7-windows-msvc" => Some("__chkstk"),
        "x86_64-pc-windows-gnu" | "x86_64-win7-windows-gnu" | "x86_64-pc-windows-gnullvm" =>
            Some("___chkstk_ms"),
        _ => None,
    }
}
""")
anchor = '            let defaults = cranelift_module::default_libcall_names();'
change("driver/aot.rs", anchor, anchor + """
            let defaults = if let Some(probe) = crate::rustle_win64_probe(tcx.sess) {
                Box::new(move |call| match call {
                    cranelift_codegen::ir::LibCall::Probestack => probe.to_owned(),
                    _ => defaults(call),
                }) as Box<dyn Fn(cranelift_codegen::ir::LibCall) -> String + Send + Sync>
            } else { defaults };""")
