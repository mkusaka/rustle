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
            self.unwind_context.add_function(&mut self.module, func, ctx, &landings);
        }""")
