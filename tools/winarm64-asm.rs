// Only self-contained, relocation-free assembly can be moved from ELF to
// COFF this way. Preserve binding and offsets. Never drop data or fixups.
fn rustle_windows_arm_text(
    output: &mut object::write::Object<'_>,
    path: &std::path::Path,
) -> Result<(), String> {
    use object::{
        Architecture, BinaryFormat, Object as _, ObjectSection as _, ObjectSymbol as _,
        SectionFlags, SectionKind, SymbolFlags, SymbolKind, SymbolScope, elf, write,
    };
    let bytes = std::fs::read(path).map_err(|e| e.to_string())?;
    let file = object::File::parse(&*bytes).map_err(|e| e.to_string())?;
    if file.format() != BinaryFormat::Elf
        || !file.is_little_endian()
        || file.architecture() != Architecture::Aarch64
        || output.format() != BinaryFormat::Coff
        || output.architecture() != Architecture::Aarch64
    {
        return Err("expected AArch64 ELF assembly for ARM64 COFF".into());
    }
    // object 0.39 uses u64 for the section flags and u32 for constants.
    // object 0.40 uses typed flags for both.
    fn exact<T: PartialEq>(flags: T, expected: impl Into<T>) -> bool {
        flags == expected.into()
    }
    let mut text = None;
    for section in file.sections() {
        let name = section.name().map_err(|e| e.to_string())?;
        if section.relocations().next().is_some() {
            return Err(format!(
                "Windows ARM64 assembly cannot import relocations in {name}"
            ));
        }
        match name {
            ".text"
                if text.is_none()
                    && section.kind() == SectionKind::Text
                    && matches!(section.flags(), SectionFlags::Elf { sh_flags, .. }
                    if exact(sh_flags, elf::SHF_ALLOC | elf::SHF_EXECINSTR)) =>
            {
                text = Some(section)
            }
            ".data" | ".bss" if section.size() == 0 => {}
            ".symtab" | ".strtab" | ".shstrtab" if section.kind() == SectionKind::Metadata => {}
            _ => {
                return Err(format!(
                    "Windows ARM64 assembly cannot import section {name}"
                ));
            }
        }
    }
    let text = text.ok_or("missing ARM64 assembly text")?;
    let align = text.align().max(4);
    if !align.is_power_of_two() || align > 8192 {
        return Err("unsupported Windows ARM64 assembly alignment".into());
    }
    let section = output.add_section(Vec::new(), b".text".to_vec(), SectionKind::Text);
    output.set_section_data(
        section,
        text.data().map_err(|e| e.to_string())?.to_vec(),
        align,
    );
    for symbol in file.symbols() {
        if symbol.kind() == SymbolKind::Section {
            continue;
        }
        let name = symbol.name().map_err(|e| e.to_string())?;
        if symbol.is_local() && matches!(name.split('.').next(), Some("$x" | "$d")) {
            continue;
        }
        if symbol.section_index() != Some(text.index())
            || symbol.is_weak()
            || !matches!(symbol.kind(), SymbolKind::Unknown | SymbolKind::Text)
            || !matches!(symbol.flags(), SymbolFlags::Elf { st_other, .. } if st_other == Default::default())
            || symbol
                .address()
                .checked_add(symbol.size())
                .is_none_or(|v| v > text.size())
        {
            return Err(format!(
                "Windows ARM64 assembly cannot import symbol {name}"
            ));
        }
        let scope = if symbol.is_local() {
            SymbolScope::Compilation
        } else {
            SymbolScope::Dynamic
        };
        let id = if let Some(id) = output.symbol_id(name.as_bytes()) {
            let old = output.symbol_mut(id);
            if !old.is_undefined() || old.weak || old.kind != SymbolKind::Text {
                return Err(format!("conflicting Windows ARM64 assembly symbol {name}"));
            }
            old.scope = scope;
            id
        } else {
            output.add_symbol(write::Symbol {
                name: name.as_bytes().to_vec(),
                value: 0,
                size: 0,
                kind: SymbolKind::Text,
                scope,
                weak: false,
                section: write::SymbolSection::Undefined,
                flags: SymbolFlags::None,
            })
        };
        output.set_symbol_data(id, section, symbol.address(), symbol.size());
    }
    Ok(())
}
