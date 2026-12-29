"""Preserve explicit weak definitions and ELF ODR function groups in cg_clif."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected ODR lowering anchor in {file}")
    path.write_text(text.replace(anchor, new))


# Preemptible produces a weak ELF definition and keeps references interposable.
# Ordinary undefined imports retain their existing reference semantics.
weak = "RLinkage::LinkOnceAny | RLinkage::LinkOnceODR | RLinkage::WeakODR"
anchor = "        (RLinkage::WeakAny, Visibility::Default) => Linkage::Preemptible,"
replace("linkage.rs", anchor, anchor + f"\n        ({weak}, _) => Linkage::Preemptible,")
anchor = "            RLinkage::ExternalWeak | RLinkage::WeakAny => Linkage::Preemptible,"
replace("linkage.rs", anchor, anchor + f"\n            {weak} => Linkage::Preemptible,")

driver = "driver/aot.rs"
module = "unwind_module.rs"
# Like rustc's LLVM backend, group LinkOnceODR and WeakODR function bodies.
# Plain linkonce and statics need only weak binding. Never put unrelated
# symbols in a discardable section, even with -Zfunction-sections=no.
anchor = "    let mut module = make_module(tcx, cgu_name.as_str(), named);"
replace(driver, anchor, """    let odr = |linkage| matches!(linkage, RLinkage::LinkOnceODR | RLinkage::WeakODR);
    let groups = tcx.sess.target.supports_comdat()
        && mono_items.iter().any(|(item, data)| matches!(item, MonoItem::Fn(_)) && odr(data.linkage));
    let mut module = make_module(tcx, cgu_name.as_str(), named || groups);""")
# Naked definitions live in the assembler object. Let rustc's naked-asm
# writer emit .weak. Wide ABI entry thunks already respect Preemptible.
replace(driver, "                            linkage: RLinkage::External,", f"""                            linkage: match item_data.linkage {{
                                {weak} | RLinkage::WeakAny => item_data.linkage,
                                _ => RLinkage::External,
                            }},""")
anchor = "                if let Some(body) = wide {"
replace(driver, anchor, """                let group_body = groups && wide.is_none() && odr(item_data.linkage);
""" + anchor)
anchor = "                module.codegened_functions.push(codegened_function);"
replace(driver, anchor, """                if group_body {
                    module.module.odr_functions.push(codegened_function.func_id);
                }
""" + anchor)
anchor = "    gnu_retain: bool,"
replace(module, anchor, anchor + "\n    pub(crate) odr_functions: Vec<FuncId>,")
replace(module, "gnu_retain: false,", "gnu_retain: false, odr_functions: Vec::new(),")
anchor = "        self.unwind_context.emit(&mut product);"
replace(module, anchor, """        if product.object.format() == cranelift_object::object::BinaryFormat::Elf {
            use cranelift_object::object::ComdatKind;
            for id in self.odr_functions {
                let symbol = product.function_symbol(id);
                let section = product.object.symbol(symbol).section.id().expect("defined ODR body");
                if let SectionFlags::Elf { sh_flags, .. } = product.object.section_flags_mut(section) {
                    *sh_flags |= elf::SHF_GROUP;
                }
                product.object.add_comdat(write::Comdat {
                    kind: ComdatKind::Any,
                    symbol,
                    sections: vec![section],
                });
            }
        }
""" + anchor)
