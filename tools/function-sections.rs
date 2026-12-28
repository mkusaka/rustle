// Cranelift gives every per-function section the same name. Changing the
// shared string in place would rename unrelated functions, so extend a copy
// of the string table and point only the requested section headers at it.
fn rustle_name_functions(
    bytes: &mut Vec<u8>,
    mut names: rustc_data_structures::fx::FxHashMap<String, String>,
) -> Result<(), Box<dyn std::error::Error>> {
    use object::read::elf::{ElfFile64, FileHeader as _, SectionHeader as _};
    use object::{Object as _, ObjectSection as _, ObjectSymbol as _, elf};
    use rustc_data_structures::fx::FxHashMap;
    type Header = elf::SectionHeader64<object::LittleEndian>;

    let file = ElfFile64::<object::LittleEndian>::parse(bytes.as_slice())?;
    let endian = file.endian();
    let mut targets = FxHashMap::default();
    for symbol in file.symbols() {
        if symbol.kind() == object::SymbolKind::Text
            && let Some(name) = names.remove(symbol.name()?)
        {
            let index = symbol.section_index().ok_or("missing function section")?;
            if targets.insert(index.0, name).is_some() {
                return Err("custom section requires an independent function section".into());
            }
        }
    }
    if !names.is_empty() {
        return Err("missing link_section function symbol".into());
    }

    let index = file
        .elf_header()
        .section_strings_index(endian, bytes.as_slice())?;
    let table = file.section_by_index(index)?;
    let mut strings = table.data()?.to_vec();
    let position = |hdr: &Header| hdr as *const Header as usize - bytes.as_ptr() as usize;
    let table_header = position(table.elf_section_header());
    let mut updates = Vec::new();
    for section in file.sections() {
        let hdr = section.elf_section_header();
        let rela = hdr.sh_type(endian) == elf::SHT_RELA;
        let key = if rela {
            hdr.sh_info(endian) as usize
        } else {
            section.index().0
        };
        if let Some(name) = targets.get(&key) {
            updates.push((position(hdr), u32::try_from(strings.len())?));
            if rela {
                strings.extend_from_slice(b".rela");
            }
            strings.extend_from_slice(name.as_bytes());
            strings.push(0);
        }
    }

    let start = u64::try_from(bytes.len())?;
    let size = u64::try_from(strings.len())?;
    bytes.extend_from_slice(&strings);
    let offset = table_header + std::mem::offset_of!(Header, sh_offset);
    let length = table_header + std::mem::offset_of!(Header, sh_size);
    bytes[offset..offset + 8].copy_from_slice(&start.to_le_bytes());
    bytes[length..length + 8].copy_from_slice(&size.to_le_bytes());
    for (position, name) in updates {
        let offset = position + std::mem::offset_of!(Header, sh_name);
        bytes[offset..offset + 4].copy_from_slice(&name.to_le_bytes());
    }
    Ok(())
}
