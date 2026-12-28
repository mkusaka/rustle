// object::write does not expose a section's sh_link. Resolve each stack
// record's relocation against the serialized ELF indices before writing.
fn rustle_link_stack_sizes(bytes: &mut [u8]) -> Result<(), Box<dyn std::error::Error>> {
    use object::read::elf::ElfFile64;
    use object::{Object as _, ObjectSection as _, ObjectSymbol as _, RelocationTarget, elf};
    type Header = elf::SectionHeader64<object::LittleEndian>;
    let file = ElfFile64::<object::LittleEndian>::parse(&*bytes)?;
    let mut links = Vec::new();
    for section in file.sections() {
        if section.name_bytes()? != b".stack_sizes" {
            continue;
        }
        let (_, reloc) = section
            .relocations()
            .next()
            .ok_or("missing stack size relocation")?;
        let RelocationTarget::Symbol(symbol) = reloc.target() else {
            return Err("missing stack size symbol".into());
        };
        let target = file
            .symbol_by_index(symbol)?
            .section_index()
            .ok_or("missing code section")?;
        let offset =
            section.elf_section_header() as *const Header as usize - bytes.as_ptr() as usize;
        links.push((offset, u32::try_from(target.0)?));
    }
    for (offset, target) in links {
        let link = offset + std::mem::offset_of!(Header, sh_link);
        let flags = offset + std::mem::offset_of!(Header, sh_flags);
        bytes[link..link + 4].copy_from_slice(&target.to_le_bytes());
        bytes[flags..flags + 8].copy_from_slice(&0x80u64.to_le_bytes()); // SHF_LINK_ORDER
    }
    Ok(())
}
