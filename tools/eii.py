"""Lower rustc's externally implementable items on x86-64 ELF."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
aot = src / "driver/aot.rs"
module = src / "unwind_module.rs"


def insert(path, anchor, text):
    source = path.read_text()
    if source.count(anchor) != 1:
        raise SystemExit(f"Unexpected EII anchor in {path.name}")
    path.write_text(source.replace(anchor, text + anchor))


insert(module, "    pub(crate) function_sections:", """
    pub(crate) eii_statics: Vec<(String, String, bool)>,
""")
insert(module, "function_sections: Default::default(),", "eii_statics: Vec::new(), ")
insert(aot, "                let flags = attrs.flags;", r'''
                // A tail transfer preserves all arguments, including the
                // track_caller location and indirect result pointer.
                for &(alias, linkage, _) in &attrs.foreign_item_symbol_aliases {
                    let entry = tcx.symbol_name(Instance::mono(tcx, alias)).name;
                    let implementation = crate::abi::vectorcall_symbol(tcx, instance).name;
                    let binding = if linkage == RLinkage::WeakAny { ".weak" } else { ".globl" };
                    let landing = if module.module.ibt { "endbr64" } else { "" };
                    module.global_asm.push_str(&format!(r#"
                        .pushsection ".text.{entry}","ax",@progbits
                        .att_syntax prefix
                        {binding} {entry:?}
                        .type {entry:?}, @function
                        {entry:?}:
                        .cfi_startproc
                        {landing}
                        jmp {implementation:?}
                        .cfi_endproc
                        .size {entry:?}, .-{entry:?}
                        .popsection
                    "#));
                }
''')
insert(aot, "                let data_id = crate::constant::codegen_static(", """
                for &(alias, linkage, _) in &tcx.codegen_fn_attrs(def_id).foreign_item_symbol_aliases {
                    let entry = tcx.symbol_name(Instance::mono(tcx, alias)).name;
                    let implementation = tcx.symbol_name(Instance::mono(tcx, def_id)).name;
                    module.module.eii_statics.push((
                        entry.to_owned(), implementation.to_owned(), linkage == RLinkage::WeakAny,
                    ));
                }
""")
insert(aot, "    let function_sections = std::mem::take(", """
    let eii_statics = std::mem::take(&mut module.eii_statics);
""")
insert(aot, "    for (name, data) in lto::sections(summaries) {", """
    for (name, implementation, weak) in eii_statics {
        // Both static names must have the same address. Upgrade imports
        // in place so existing relocations retain their SymbolId.
        let obj = &mut product.object;
        let target = obj.symbol_id(implementation.as_bytes())
            .ok_or_else(|| format!("missing EII implementation {implementation}"))?;
        let src = obj.symbol(target);
        if src.section.id().is_none() {
            return Err(format!("undefined EII implementation {implementation}"));
        }
        let symbol = object::write::Symbol {
            name: name.as_bytes().to_vec(), value: src.value, size: src.size,
            kind: src.kind, scope: object::SymbolScope::Dynamic, weak,
            section: src.section, flags: object::SymbolFlags::None,
        };
        if let Some(id) = obj.symbol_id(name.as_bytes()) {
            if obj.symbol(id).section != object::write::SymbolSection::Undefined {
                return Err(format!("duplicate EII symbol {name}"));
            }
            *obj.symbol_mut(id) = symbol;
        } else {
            obj.add_symbol(symbol);
        }
    }
""")
