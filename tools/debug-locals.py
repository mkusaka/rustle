"""Track stack-resident Rust arguments and named locals in full debuginfo."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new, count=1):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != count:
        raise SystemExit(f"Unexpected {file} debug-locals anchor {anchor!r}")
    path.write_text(text.replace(anchor, new))


anchor = "    for bb in fx.mir.basic_blocks.iter() {"
replace("analyze.rs", anchor, """    if crate::debuginfo::debug_homes(fx) {
        for var in &fx.mir.var_debug_info {
            if let Some(local) = crate::debuginfo::debug_local(var) {
                flag_map[local] = SsaKind::NotSsa;
            }
        }
    }

""" + anchor)
anchor = "    fx.bcx.seal_all_blocks();"
replace("base.rs", anchor, "    crate::debuginfo::record_debug_homes(&mut fx, type_dbg);\n" + anchor)
module = "debuginfo/mod.rs"
anchor = "pub(crate) struct FunctionDebugContext {"
replace(module, anchor, anchor + "\n    homes: Vec<(UnitEntryId, StackSlot, i64)>,")
anchor = "source_loc_set: IndexSet::new(),"
replace(module, anchor, "homes: Vec::new(), " + anchor, 2)
anchor = "        let end = self.create_debug_lines(debug_context, func_id, context);"
replace(module, anchor, "        self.locate_debug_homes(debug_context, context);\n" + anchor)
with (src / module).open("a") as output:
    output.write("\n" + Path(__file__).with_suffix(".rs").read_text())
