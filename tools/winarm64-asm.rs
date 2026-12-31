// Import verified text relocations from GNU as. A zero ELF addend and
// empty instruction field are required because COFF encodes its addend
// in place. Page relocations currently require a definition in this CGU.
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
    let mut naked = std::collections::BTreeMap::new();
    let mut text = None;
    let mut rela_bytes = None;
    for section in file.sections() {
        let name = section.name().map_err(|e| e.to_string())?;
        if name != ".text" && section.relocations().next().is_some() {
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
            name if name.starts_with(".rustle.coff.") => {
                let (coff, leader) = if let Some(key) = name.strip_prefix(".rustle.coff.gnu.") {
                    (format!(".text${key}"), key)
                } else if let Some(key) = name.strip_prefix(".rustle.coff.ms.") {
                    (".text".to_string(), key)
                } else {
                    return Err("invalid Windows ARM64 naked section".into());
                };
                if leader.is_empty()
                    || section.size() == 0
                    || section.kind() != SectionKind::Text
                    || !section.align().is_power_of_two()
                    || section.align() > 8192
                    || !matches!(section.flags(), SectionFlags::Elf { sh_flags, .. }
                    if exact(sh_flags, elf::SHF_ALLOC | elf::SHF_EXECINSTR))
                {
                    return Err("invalid Windows ARM64 naked text".into());
                }
                naked.insert(section.index().0, (coff, leader, section));
            }
            ".data" | ".bss" if section.size() == 0 => {}
            ".rela.text" if section.kind() == SectionKind::Metadata && rela_bytes.is_none() => {
                rela_bytes = Some(section.size());
            }
            ".symtab" | ".strtab" | ".shstrtab" if section.kind() == SectionKind::Metadata => {}
            _ => {
                return Err(format!(
                    "Windows ARM64 assembly cannot import section {name}"
                ));
            }
        }
    }
    let text = text.ok_or("missing ARM64 assembly text")?;
    let mut fixups = std::collections::BTreeMap::new();
    let code = text.data().map_err(|e| e.to_string())?;
    for (offset, reloc) in text.relocations() {
        use object::{RelocationFlags, RelocationTarget, pe};
        let RelocationTarget::Symbol(index) = reloc.target() else {
            return Err("Windows ARM64 assembly requires a named relocation target".into());
        };
        let RelocationFlags::Elf { r_type } = reloc.flags() else {
            return Err("expected ELF relocation in Windows ARM64 assembly".into());
        };
        let start =
            usize::try_from(offset).map_err(|_| "ARM64 assembly relocation offset overflow")?;
        let bytes = code
            .get(start..)
            .and_then(|s| s.get(..4))
            .ok_or("truncated Windows ARM64 assembly relocation")?;
        let word = u32::from_le_bytes(bytes.try_into().unwrap());
        if reloc.addend() != 0 || reloc.has_implicit_addend() || offset % 4 != 0 {
            return Err("Windows ARM64 assembly requires aligned zero-addend relocations".into());
        }
        let typ = match r_type {
            elf::R_AARCH64_CALL26 if word == 0x9400_0000 => pe::IMAGE_REL_ARM64_BRANCH26,
            elf::R_AARCH64_JUMP26 if word == 0x1400_0000 => pe::IMAGE_REL_ARM64_BRANCH26,
            elf::R_AARCH64_ADR_PREL_PG_HI21 if word & 0xffff_ffe0 == 0x9000_0000 => {
                pe::IMAGE_REL_ARM64_PAGEBASE_REL21
            }
            elf::R_AARCH64_ADD_ABS_LO12_NC if word & 0xffff_fc00 == 0x9100_0000 => {
                pe::IMAGE_REL_ARM64_PAGEOFFSET_12A
            }
            _ if word & 0x3b3f_fc00 == 0x3900_0000 => {
                // LDR/STR unsigned offset, including 16-byte SIMD Q.
                let scale = if word & 0x0480_0000 == 0x0480_0000 {
                    4
                } else {
                    word >> 30
                };
                let expected = [
                    elf::R_AARCH64_LDST8_ABS_LO12_NC,
                    elf::R_AARCH64_LDST16_ABS_LO12_NC,
                    elf::R_AARCH64_LDST32_ABS_LO12_NC,
                    elf::R_AARCH64_LDST64_ABS_LO12_NC,
                    elf::R_AARCH64_LDST128_ABS_LO12_NC,
                ][scale as usize];
                if r_type != expected {
                    return Err(
                        "Windows ARM64 assembly load/store relocation width mismatch".into(),
                    );
                }
                pe::IMAGE_REL_ARM64_PAGEOFFSET_12L
            }
            _ => return Err("Windows ARM64 assembly cannot import relocation in .text".into()),
        };
        if fixups.insert(offset, (index, typ)).is_some() {
            return Err("duplicate Windows ARM64 assembly relocation".into());
        }
    }
    if rela_bytes.unwrap_or(0) != fixups.len() as u64 * 24 {
        return Err("unexpected Windows ARM64 assembly relocation table".into());
    }
    let align = text.align().max(4);
    if !align.is_power_of_two() || align > 8192 {
        return Err("unsupported Windows ARM64 assembly alignment".into());
    }
    let section = output.add_section(Vec::new(), b".text".to_vec(), SectionKind::Text);
    output.set_section_data(section, code.to_vec(), align);
    for symbol in file.symbols() {
        if symbol.kind() == SymbolKind::Section {
            continue;
        }
        let name = symbol.name().map_err(|e| e.to_string())?;
        if symbol.is_local() && matches!(name.split('.').next(), Some("$x" | "$d")) {
            continue;
        }
        let mut dest = section;
        let key = symbol.section_index().map(|i| i.0);
        let mut comdat = false;
        if let Some((coff, leader, body)) = key.and_then(|i| naked.remove(&i)) {
            if name != leader
                || symbol.is_local()
                || symbol.address() != 0
                || symbol.size() > body.size()
                || output.symbol_id(name.as_bytes()).is_some()
            {
                return Err(format!("invalid Windows ARM64 naked symbol {name}"));
            }
            dest = output.add_section(Vec::new(), coff.into_bytes(), SectionKind::Text);
            output.set_section_data(
                dest,
                body.data().map_err(|e| e.to_string())?.to_vec(),
                body.align().max(4),
            );
            output.section_symbol(dest);
            comdat = true;
        }
        if (!comdat && !symbol.is_undefined() && symbol.section_index() != Some(text.index()))
            || symbol.is_weak()
            || !matches!(symbol.kind(), SymbolKind::Unknown | SymbolKind::Text)
            || !matches!(symbol.flags(), SymbolFlags::Elf { st_other, .. } if st_other == Default::default())
            || !comdat
                && symbol
                    .address()
                    .checked_add(symbol.size())
                    .is_none_or(|v| v > text.size())
        {
            return Err(format!(
                "Windows ARM64 assembly cannot import symbol {name}"
            ));
        }
        if symbol.is_undefined() {
            if symbol.is_local() || !fixups.values().any(|(index, _)| *index == symbol.index()) {
                return Err(format!("unexpected Windows ARM64 assembly import {name}"));
            }
            // Resolve after all definitions have been entered.
            continue;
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
        output.set_symbol_data(id, dest, symbol.address(), symbol.size());
        if comdat {
            output.add_comdat(write::Comdat {
                kind: object::ComdatKind::NoDuplicates,
                symbol: id,
                sections: vec![dest],
            });
        }
    }
    if !naked.is_empty() {
        return Err("missing Windows ARM64 naked section leader".into());
    }
    for (offset, (index, typ)) in fixups {
        let branch = typ == object::pe::IMAGE_REL_ARM64_BRANCH26;
        let target = file.symbol_by_index(index).map_err(|e| e.to_string())?;
        let name = target.name_bytes().map_err(|e| e.to_string())?;
        if name.is_empty() || !matches!(target.kind(), SymbolKind::Unknown | SymbolKind::Text) {
            return Err("Windows ARM64 assembly requires a named relocation target".into());
        }
        let symbol = if let Some(id) = output.symbol_id(name) {
            if branch && output.symbol(id).kind != SymbolKind::Text {
                return Err("Windows ARM64 assembly cannot branch to a data symbol".into());
            }
            if !branch
                && (output.symbol(id).is_undefined()
                    || !matches!(output.symbol(id).kind, SymbolKind::Data | SymbolKind::Text))
            {
                return Err(
                    "Windows ARM64 page relocation requires a local text or data definition".into(),
                );
            }
            id
        } else if branch && target.is_undefined() {
            output.add_symbol(write::Symbol {
                name: name.to_vec(),
                value: 0,
                size: 0,
                kind: SymbolKind::Text,
                scope: SymbolScope::Unknown,
                weak: false,
                section: write::SymbolSection::Undefined,
                flags: SymbolFlags::None,
            })
        } else {
            return Err("missing Windows ARM64 assembly relocation symbol".into());
        };
        output
            .add_relocation(
                section,
                write::Relocation {
                    offset,
                    symbol,
                    addend: 0,
                    flags: object::RelocationFlags::Coff { typ },
                },
            )
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}
