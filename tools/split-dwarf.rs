// In DWARF 5 the ID belongs in the header. Move the first attribute's
// payload before the root abbreviation code so all DIE references after
// the root and all relocation offsets are preserved.
fn split_header(info: &mut [u8], kind: gimli::DwUt) -> std::io::Result<()> {
    if info.len() < 21 || info[6] != gimli::DW_UT_compile.0 || info[12] != 1 {
        return Err(std::io::Error::other("unexpected split DWARF 5 header"));
    }
    info[6] = kind.0;
    info[12..21].rotate_left(1);
    Ok(())
}

// Split CUs use address indices. Gimli emits ULEB128 for
// DW_FORM_udata, exactly the required payload. Rewrite only the abbreviation
// forms for PC attributes. All DIE offsets and unit references stay valid.
fn split_abbrev(mut bytes: &[u8], version: u16, skeleton: bool) -> std::io::Result<Vec<u8>> {
    let v5 = version == 5;
    fn take(bytes: &mut &[u8]) -> std::io::Result<u64> {
        let mut result = 0;
        for shift in (0..35).step_by(7) {
            let Some((byte, rest)) = bytes.split_first() else {
                break;
            };
            *bytes = rest;
            result |= u64::from(byte & 127) << shift;
            if byte & 128 == 0 {
                return Ok(result);
            }
        }
        Err(std::io::Error::other("invalid DWARF abbreviation"))
    }
    let mut out = Vec::new();
    loop {
        let start = bytes;
        if take(&mut bytes)? == 0 {
            out.push(0);
            return Ok(out);
        }
        let tag = take(&mut bytes)?;
        take(&mut bytes)?; // children flag
        if skeleton {
            if tag != u64::from(gimli::DW_TAG_compile_unit.0) || start[0] != 1 {
                return Err(std::io::Error::other("unexpected split skeleton tag"));
            }
            out.extend_from_slice(&[1, gimli::DW_TAG_skeleton_unit.0 as u8, 0]);
        } else {
            out.extend_from_slice(&start[..start.len() - bytes.len()]);
        }
        loop {
            let name = take(&mut bytes)?;
            let mut form = take(&mut bytes)?;
            if v5 && name == u64::from(gimli::DW_AT_GNU_dwo_id.0) {
                continue;
            }
            if !skeleton
                && (name == u64::from(gimli::DW_AT_low_pc.0)
                    || (version < 4 && name == u64::from(gimli::DW_AT_high_pc.0)))
            {
                if form != u64::from(gimli::DW_FORM_udata.0) {
                    return Err(std::io::Error::other("unexpected split address form"));
                }
                form = u64::from(
                    if v5 {
                        gimli::DW_FORM_addrx
                    } else {
                        gimli::DW_FORM_GNU_addr_index
                    }
                    .0,
                );
            }
            gimli::leb128::write::unsigned(&mut out, name)?;
            gimli::leb128::write::unsigned(&mut out, form)?;
            if name == 0 {
                break;
            }
        }
    }
}

impl DebugContext {
    pub(crate) fn write_dwo(
        &mut self,
        product: &mut ObjectProduct,
    ) -> std::io::Result<Option<std::path::PathBuf>> {
        use gimli::write::{DwarfUnit, LineProgram};
        use std::hash::{DefaultHasher, Hash, Hasher};
        use std::io::Error;

        let Some((path, name)) = self.split.take() else {
            return Ok(None);
        };
        let encoding = self.dwarf.unit.encoding();
        let mut full = std::mem::replace(&mut self.dwarf, DwarfUnit::new(encoding));
        let v5 = encoding.version == 5;
        let name_attr = if v5 {
            gimli::DW_AT_dwo_name
        } else {
            gimli::DW_AT_GNU_dwo_name
        };
        std::mem::swap(&mut self.dwarf.line_strings, &mut full.line_strings);
        self.dwarf.unit.line_program =
            std::mem::replace(&mut full.unit.line_program, LineProgram::none());
        // With no functions, only the full unit has file references.
        // Keep the source table on the skeleton even for static-only CGUs.
        if self.dwarf.unit.line_program.is_empty() {
            self.dwarf
                .unit
                .line_program
                .begin_sequence(Some(Address::Constant(0)));
            self.dwarf.unit.line_program.end_sequence(0);
        }
        let root = full.unit.root();
        let die = full.unit.get_mut(root);
        let Some(AttributeValue::StringRef(dir)) = die.get(gimli::DW_AT_comp_dir) else {
            return Err(Error::other("missing compilation directory"));
        };
        let dir = full.strings.get(*dir).to_vec();
        die.delete(gimli::DW_AT_comp_dir);
        die.delete(gimli::DW_AT_low_pc);
        die.set(name_attr, AttributeValue::String(name.clone()));

        // Inline strings avoid relocations and remain valid when rustc's
        // packager combines multiple independent units into one .dwp.
        let mut pending = vec![root];
        while let Some(id) = pending.pop() {
            let die = full.unit.get_mut(id);
            pending.extend(die.children().copied());
            for attr in die.attrs_mut() {
                if let AttributeValue::StringRef(id) = attr.get() {
                    attr.set(AttributeValue::String(full.strings.get(*id).to_vec()));
                }
            }
        }
        let mut sections = Sections::new(EndianVec::new(self.endian));
        full.write(&mut sections)
            .map_err(|err| Error::other(err.to_string()))?;
        let abbrev = split_abbrev(sections.debug_abbrev.slice(), encoding.version, false)?;
        let mut info = sections.debug_info.take();
        // DWARF32 v2–4 header (11 bytes), root abbreviation 1, reserved ID.
        if v5 {
            split_header(&mut info, gimli::DW_UT_split_compile)?;
        } else if info.get(11..20) != Some(&[1, 0, 0, 0, 0, 0, 0, 0, 0]) {
            return Err(Error::other("unexpected split CU header"));
        }
        let mut hash = DefaultHasher::new();
        info.hash(&mut hash);
        abbrev.hash(&mut hash);
        let id = hash.finish().max(1);
        info[12..20].copy_from_slice(&id.to_le_bytes());

        let skeleton = self.dwarf.unit.root();
        let skeleton = self.dwarf.unit.get_mut(skeleton);
        skeleton.set(gimli::DW_AT_GNU_dwo_id, AttributeValue::Data8(id));
        skeleton.set(gimli::DW_AT_comp_dir, AttributeValue::String(dir));
        skeleton.set(name_attr, AttributeValue::String(name));
        skeleton.set(
            gimli::DW_AT_low_pc,
            AttributeValue::Address(Address::Constant(0)),
        );
        if !self.addresses.is_empty() {
            // Gimli has no typed debug_addr offset. Retarget this
            // DW_FORM_sec_offset relocation when installing the sections.
            skeleton.set(
                if v5 {
                    gimli::DW_AT_addr_base
                } else {
                    gimli::DW_AT_GNU_addr_base
                },
                AttributeValue::DebugMacinfoRef(gimli::DebugMacinfoOffset(if v5 { 8 } else { 0 })),
            );
        }
        let mut separate = object::write::Object::new(
            object::BinaryFormat::Elf,
            product.object.architecture(),
            object::Endianness::Little,
        );
        // GNU RISC-V linkers and readers use the ABI bits in e_flags even
        // for debug-only ELF files. Match the code object's RVC and ABI.
        if product.object.architecture() == object::Architecture::Riscv64 {
            separate.flags = product.object.flags;
        }
        let dwo = if self.single_dwo {
            &mut product.object
        } else {
            &mut separate
        };
        for (name, data) in [(".debug_info.dwo", info), (".debug_abbrev.dwo", abbrev)] {
            let section = dwo.add_section(
                Vec::new(),
                name.as_bytes().to_vec(),
                object::SectionKind::Debug,
            );
            if let object::SectionFlags::Elf { sh_flags, .. } = dwo.section_flags_mut(section) {
                *sh_flags |= object::elf::SHF_EXCLUDE;
            }
            dwo.set_section_data(section, data, 1);
        }
        if self.single_dwo {
            return Ok(None);
        }
        std::fs::write(&path, dwo.write().map_err(Error::other)?)?;
        Ok(Some(path))
    }

    fn write_addresses(
        &self,
        product: &mut ObjectProduct,
        sections: &mut Sections<WriterRelocate>,
        map: &mut FxHashMap<SectionId, <ObjectProduct as WriteDebugInfo>::SectionId>,
    ) {
        let mut addresses = WriterRelocate::new(self.endian);
        if self.dwarf.unit.version() == 5 {
            addresses
                .write_u32(4 + self.addresses.len() as u32 * 8)
                .unwrap();
            addresses.write_u16(5).unwrap();
            addresses.write_u8(8).unwrap();
            addresses.write_u8(0).unwrap();
        }
        for &addr in &self.addresses {
            addresses.write_address(addr, 8).unwrap();
        }
        let section = product.add_debug_section(SectionId::DebugAddr, addresses.writer.take());
        map.insert(SectionId::DebugAddr, section);
        for reloc in &addresses.relocs {
            product.add_debug_reloc(map, &section, reloc, true);
        }
        for reloc in &mut sections.debug_info.relocs {
            if matches!(reloc.name, DebugRelocName::Section(SectionId::DebugMacinfo)) {
                reloc.name = DebugRelocName::Section(SectionId::DebugAddr);
            }
        }
    }
}
