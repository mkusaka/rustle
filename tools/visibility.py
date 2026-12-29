"""Preserve rustc's per-definition ELF visibility in the staged Cranelift backend."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected visibility anchor in {file}: {anchor}")
    path.write_text(text.replace(anchor, new))


# Cranelift has Hidden for functions but no Protected. Keep the latter
# exported and set ELF visibility after Cranelift creates the symbol.
anchor = "        (RLinkage::External, Visibility::Hidden) => Linkage::Hidden,"
replace("linkage.rs", anchor, anchor + """
        (RLinkage::External, Visibility::Protected) if is_compiler_builtins => Linkage::Hidden,
        (RLinkage::External, Visibility::Protected) => Linkage::Export,""")

driver = "driver/aot.rs"
anchor = "pub(crate) struct AotModule {"
replace(driver, anchor, anchor + "\n    elf_visibility: Vec<(String, Visibility)>,")
anchor = "    AotModule {\n        producer,"
replace(driver, anchor, anchor + "\n        elf_visibility: Vec::new(),")

# Use the CGU decision. In particular C exports and explicit linkage
# keep default visibility even when Rust symbols are protected or hidden.
anchor = "    for (mono_item, item_data) in mono_items {"
replace(driver, anchor, """    let adjust_visibility = tcx.sess.default_visibility()
        != rustc_target::spec::SymbolVisibility::Interposable;
""" + anchor + """
        if adjust_visibility && item_data.linkage == RLinkage::External
            && item_data.visibility != Visibility::Default
        {
            let instance = match mono_item {
                MonoItem::Fn(instance) if item_data.visibility == Visibility::Protected
                    && !tcx.is_compiler_builtins(LOCAL_CRATE) => Some(instance),
                // get_static_linkage exports reachable statics even when rustc
                // gave them hidden or protected visibility.
                MonoItem::Static(id) if tcx.is_reachable_non_generic(id) => Some(Instance::mono(tcx, id)),
                _ => None,
            };
            if let Some(instance) = instance {
                let name = crate::abi::vectorcall_symbol(tcx, instance).name;
                module.elf_visibility.push((name.to_owned(), item_data.visibility));
            }
        }""")

# Naked functions already get .protected from rustc_codegen_ssa.
# Wide SIMD entry wrappers are emitted in a separate assembly object.
anchor = "                    let wrapper = crate::abi::wide_entry(tcx, instance, &body, linkage, entry_pad.take());"
replace(driver, anchor, r"""                    if item_data.visibility == Visibility::Protected && linkage == Linkage::Export {
                        let name = crate::abi::vectorcall_symbol(tcx, instance).name;
                        module.global_asm.push_str(&format!("\n.protected {name:?}\n"));
                    }
""" + anchor)
anchor = "    producer_str: &str,"
replace(driver, anchor, anchor + "\n    elf_visibility: Vec<(String, Visibility)>,")
anchor = "            &aot_module.producer,"
replace(driver, anchor, anchor + "\n            aot_module.elf_visibility,")
anchor = "    if product.object.format() == cranelift_object::object::BinaryFormat::Elf {"
replace(driver, anchor, anchor + """
        use cranelift_object::object::{elf, SymbolFlags};
        for (name, visibility) in elf_visibility {
            // Assembly-only definitions can appear as imports here.
            let Some(id) = product.object.symbol_id(name.as_bytes()) else { continue };
            if product.object.symbol(id).is_undefined() {
                continue;
            }
            let vis = match visibility {
                Visibility::Hidden => elf::STV_HIDDEN,
                Visibility::Protected => elf::STV_PROTECTED,
                Visibility::Default => continue,
            };
            let SymbolFlags::Elf { st_other, .. } = product.object.symbol_flags_mut(id) else {
                return Err("expected ELF symbol flags for a visible definition".into());
            };
            *st_other = st_other.with_visibility(vis);
        }""")
