"""Keep same-line MIR paths distinct in Cranelift's DWARF line program."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, old, new, count=1):
    path = src / file
    text = path.read_text()
    if text.count(old) != count:
        raise SystemExit(f"Unexpected profiling debug-info anchor in {file}: {old[:50]}")
    path.write_text(text.replace(old, new))


# Keep the MIR block in SourceLoc identity until after machine code layout.
# Otherwise adjacent same-span instructions can be folded into one range.
module = "debuginfo/mod.rs"
replace(module, "    source_loc_set: IndexSet<(FileId, u64, u64)>,", """
    pub(crate) profile_block: Option<BasicBlock>,
    source_loc_set: IndexSet<((FileId, u64, u64), Option<BasicBlock>)>,""")
replace(module, "source_loc_set: IndexSet::new(),",
        "profile_block: None, source_loc_set: IndexSet::new(),", 2)
anchor = "        fx.bcx.switch_to_block(block);"
replace("base.rs", anchor, anchor + """
        if let Some(debug) = &mut fx.func_debug_cx
            && fx.tcx.sess.opts.unstable_opts.debuginfo_for_profiling
            && fx.tcx.sess.dwarf_version() >= 4
        {
            debug.profile_block = Some(bb);
            fx.bcx.set_srcloc(SourceLoc::default());
        }""")

lines = "debuginfo/line_info.rs"
replace(lines, "self.source_loc_set.insert_full((file_id, line, column))",
        "self.source_loc_set.insert_full(((file_id, line, column), self.profile_block))")
anchor = "        let mcr = context.compiled_code().unwrap();"
replace(lines, anchor, """        // Assign dense IDs in final address order, independently for each
        // file and line in this function. Eliminated paths consume no IDs.
        let mut paths = FxHashMap::<_, indexmap::IndexSet<BasicBlock>>::default();
""" + anchor)
replace(lines, "                let source_loc = self.source_loc_set[loc.bits() as usize];", """
                let (source_loc, block) = self.source_loc_set[loc.bits() as usize];
                if let Some(bb) = block && source_loc.1 != 0 {
                    let key = (source_loc.0, source_loc.1);
                    let (id, _) = paths.entry(key).or_default().insert_full(bb);
                    // gimli resets the discriminator after each generated row.
                    debug_context.dwarf.unit.line_program.row().discriminator = id as u64;
                }""")
