"""Keep private assembly operands visible to the separate GNU as object."""

import sys
from pathlib import Path

source = Path(sys.argv[1]) / "rustc_monomorphize/src/partitioning.rs"
text = source.read_text()
start = "    let mut mono_item_placements = UnordMap::default();"
check = "if !internalization_candidates.contains(item) {"
if text.count(start) != 1 or text.count(check) != 1:
    raise SystemExit("Unexpected rustc partitioning source")

# rustc's internalization pass assumes assembly shares a codegen unit's ELF
# object. Cranelift emits a second object. Keep existing hidden linkage on
# its operands. Never promote per-CGU local copies to global definitions.
scan = """
    let mut assembly_refs = DefIdSet::default();
    for cgu in codegen_units.iter() {
        for item in cgu.items().keys() {
            match *item {
                MonoItem::GlobalAsm(_) => {
                    if let Some(used) = cx.usage_map.used_map.get(item) {
                        assembly_refs.extend(used.iter().map(|operand| operand.def_id()));
                    }
                }
                MonoItem::Fn(instance) => {
                    use rustc_middle::mir::{InlineAsmOperand, TerminatorKind};
                    for block in cx.tcx.instance_mir(instance.def).basic_blocks.iter() {
                        let TerminatorKind::InlineAsm { operands, .. } = &block.terminator().kind
                            else { continue };
                        for operand in operands {
                            match operand {
                                InlineAsmOperand::SymFn { value } => {
                                    if let ty::FnDef(id, _) = value.const_.ty().kind() {
                                        assembly_refs.insert(*id);
                                    }
                                }
                                InlineAsmOperand::SymStatic { def_id } => {
                                    assembly_refs.insert(*def_id);
                                }
                                _ => {}
                            }
                        }
                    }
                }
                MonoItem::Static(_) => {}
            }
        }
    }
"""
text = text.replace(start, scan + start)
text = text.replace(
    check,
    "if !internalization_candidates.contains(item) || assembly_refs.contains(&item.def_id()) {",
)
source.write_text(text)
