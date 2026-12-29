"""Keep private assembly operands visible to the separate GNU as object."""

import sys
from pathlib import Path

root = Path(sys.argv[1])
ohm = sys.argv[2:] == ["--ohm-1.100.0-18"]
queries = root / "rustc_middle/src/queries.rs"
query_text = queries.read_text()
query_anchor = "    query size_estimate(key: ty::Instance<'tcx>) -> usize {"
provider_anchor = "    providers.queries.size_estimate = |tcx, instance| {"
if ohm:
    query_anchor = "    query size_estimate(key: ty::InstanceKind<'tcx>) -> usize {"
    provider_anchor = "    providers.queries.size_estimate = |tcx, def| {"
source = root / "rustc_monomorphize/src/partitioning.rs"
text = source.read_text()
start = "    let mut mono_item_placements = UnordMap::default();"
check = "if !internalization_candidates.contains(item) {"
if text.count(start) != 1 or text.count(check) != 1:
    raise SystemExit("Unexpected rustc partitioning source")

if query_text.count(query_anchor) != 1 or text.count(provider_anchor) != 1:
    raise SystemExit("Unexpected rustc query source")

# Internalization runs after every edit. Reading instance_mir here directly
# forced even unchanged bodies to be decoded. Query exactly the MIR key and
# let rustc track invalidation and remap DefIds through DefPathHash on load.
query = """
    query rustle_asm_symbols(key: ty::InstanceKind<'tcx>) -> &'tcx [DefId] {
        desc { "finding inline assembly symbols in `{}`", tcx.def_path_str(key.def_id()) }
        cache_on_disk
    }

"""
provider = """
    providers.queries.rustle_asm_symbols = |tcx, def| {
        use rustc_middle::mir::{InlineAsmOperand, TerminatorKind};
        let mut refs = Vec::new();
        for block in tcx.instance_mir(def).basic_blocks.iter() {
            let TerminatorKind::InlineAsm { operands, .. } = &block.terminator().kind
                else { continue };
            for operand in operands {
                match operand {
                    InlineAsmOperand::SymFn { value } => {
                        if let ty::FnDef(id, _) = value.const_.ty().kind() {
                            refs.push(*id);
                        }
                    }
                    InlineAsmOperand::SymStatic { def_id } => refs.push(*def_id),
                    _ => {}
                }
            }
        }
        tcx.arena.alloc_from_iter(refs)
    };

"""
query_text = query_text.replace(query_anchor, query + query_anchor)
text = text.replace(provider_anchor, provider + provider_anchor)

# rustc's internalization pass assumes assembly shares a codegen unit's ELF
# object. Cranelift emits a second object. Keep existing hidden linkage on
# its operands. Never promote per-CGU local copies to global definitions.
global_refs = """                    if let Some(used) = cx.usage_map.used_map.get(item) {
                        assembly_refs.extend(used.iter().map(|operand| operand.def_id()));
                    }"""
if ohm:
    # This fork stores spanned edges privately and already deduplicates them.
    if "cx.usage_map.used_items(item)" not in text:
        raise SystemExit("Unexpected Ohm usage map")
    global_refs = """                    assembly_refs.extend(
                        cx.usage_map.used_items(*item).map(|operand| operand.def_id())
                    );"""
scan = """
    let mut assembly_refs = DefIdSet::default();
    for cgu in codegen_units.iter() {
        for item in cgu.items().keys() {
            match *item {
                MonoItem::GlobalAsm(_) => {
""" + global_refs + """
                }
                MonoItem::Fn(instance) => {
                    assembly_refs.extend(cx.tcx.rustle_asm_symbols(instance.def).iter().copied());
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
queries.write_text(query_text)
source.write_text(text)
