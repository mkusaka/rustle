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
