// CLIF exposes encoded instructions. Use GNU as directives for a lossless
// listing of the section bytes and attach a disassembly for human readers.
fn rustle_emit_asm(
    input: &std::path::Path,
    output: &std::path::Path,
) -> Result<(), Box<dyn std::error::Error>> {
    rustle_emit_asm_with_dump(input, output, std::path::Path::new("objdump"))
}

fn rustle_emit_asm_with_dump(
    input: &std::path::Path,
    output: &std::path::Path,
    objdump: &std::path::Path,
) -> Result<(), Box<dyn std::error::Error>> {
    use object::read::elf::{ElfFile64, SectionHeader as _, Sym as _};
    use object::{
        Object as _, ObjectComdat as _, ObjectSection as _, ObjectSymbol as _, RelocationFlags,
        RelocationTarget, elf,
    };
    use std::fmt::Write as _;

    fn quote(name: &str) -> Result<String, &'static str> {
        if name.is_empty() || name.contains(['"', '\\']) || name.chars().any(char::is_control) {
            return Err("unsupported assembler identifier");
        }
        Ok(format!("\"{name}\""))
    }

    let bytes = std::fs::read(input)?;
    let file = ElfFile64::<object::LittleEndian>::parse(&*bytes)?;
    let endian = file.endian();
    let arm = file.architecture() == object::Architecture::Aarch64;
    let rv64 = file.architecture() == object::Architecture::Riscv64;
    // AArch64 GAS inserts $x and $d automatically. Preserve transitions
    // inside hand-written assembly, including inline literal pools.
    let mut mapping =
        std::collections::BTreeMap::<usize, std::collections::BTreeMap<usize, bool>>::new();
    let mut out = String::new();
    if rv64 {
        // Relocations are emitted explicitly. Do not let GAS insert its
        // own R_RISCV_ALIGN records and extra NOPs before section starts.
        writeln!(out, ".option norelax")?;
    }
    let mut labels = std::collections::BTreeMap::new();
    let mut prefix = String::from(".Lrustle_section");
    while file
        .symbols()
        .any(|s| s.name().is_ok_and(|n| n.starts_with(&prefix)))
    {
        prefix.push('_');
    }
    // GAS discards .L labels and folds references into section plus offset.
    // For GOTPCREL the offset must address the GOT slot, not the target data.
    // Give temporary symbols persistent local names so each keeps its own slot.
    let mut local = String::from("__rustle_local_");
    while file
        .symbols()
        .any(|s| s.name().is_ok_and(|n| n.starts_with(&local)))
    {
        local.push('_');
    }
    // COMDAT deduplication uses the signature spelling across objects.
    // In particular, two unrelated local .L keys may have the same symbol
    // index. Renaming both to a generated local would discard one group.
    let signatures: std::collections::BTreeSet<_> =
        file.comdats().map(|group| group.symbol().0).collect();
    let mut retained_names = std::collections::BTreeSet::new();
    // ld -r can keep two local symbols with the same name. GAS .set
    // would silently redirect both relocations to the last definition.
    let mut counts = std::collections::BTreeMap::new();
    for symbol in file.symbols() {
        *counts.entry(symbol.name()?).or_insert(0usize) += 1;
    }
    let mut section_counts = std::collections::BTreeMap::new();
    if arm || rv64 {
        for section in file.sections() {
            *section_counts.entry(section.name()?).or_insert(0usize) += 1;
        }
    }
    for symbol in file.symbols() {
        let sym = symbol.elf_symbol();
        let signature = signatures.contains(&symbol.index().0);
        if signature && matches!(sym.st_type(), elf::STT_FILE | elf::STT_SECTION) {
            return Err("COMDAT signature requires a named symbol".into());
        }
        if sym.st_type() == elf::STT_FILE {
            continue;
        }
        if sym.st_type() == elf::STT_SECTION {
            let index = symbol.section_index().ok_or("missing section")?;
            let section = file.section_by_index(index)?;
            let name = section.name()?;
            // GAS assigns STT_TLS even to temporary labels in TLS sections.
            // A debug relocation against the SECTION must retain that type.
            let target = if (arm || rv64)
                && section.elf_section_header().sh_flags(endian).0 & elf::SHF_TLS.0 != 0
                && section_counts.get(name) == Some(&1)
                && !counts.contains_key(name)
            {
                quote(name)?
            } else {
                format!("{prefix}{}", index.0)
            };
            labels.insert(symbol.index().0, target);
            continue;
        }
        if arm
            && sym.st_bind() == elf::STB_LOCAL
            && sym.st_type() == elf::STT_NOTYPE
            && let Some(section) = symbol.section_index()
            && let Some(kind @ ("$x" | "$d")) = symbol.name()?.split('.').next()
        {
            mapping
                .entry(section.0)
                .or_default()
                .insert(usize::try_from(symbol.address())?, kind == "$x");
            continue;
        }
        let name = if !signature
            && sym.st_bind() == elf::STB_LOCAL
            && (symbol.name()?.starts_with(".L") || counts[symbol.name()?] > 1)
        {
            format!("{local}{}", symbol.index().0)
        } else {
            if !retained_names.insert(symbol.name()?) {
                return Err("ambiguous assembler symbol or COMDAT signature".into());
            }
            quote(symbol.name()?)?
        };
        labels.insert(symbol.index().0, name.clone());
        match sym.st_bind() {
            elf::STB_LOCAL => writeln!(out, ".local {name}")?,
            elf::STB_GLOBAL => writeln!(out, ".globl {name}")?,
            elf::STB_WEAK => writeln!(out, ".weak {name}")?,
            _ => return Err("unsupported symbol binding".into()),
        }
        match sym.st_visibility() {
            elf::STV_DEFAULT => (),
            elf::STV_HIDDEN => writeln!(out, ".hidden {name}")?,
            elf::STV_PROTECTED => writeln!(out, ".protected {name}")?,
            elf::STV_INTERNAL => writeln!(out, ".internal {name}")?,
            _ => return Err("unsupported symbol visibility".into()),
        }
        match sym.st_type() {
            elf::STT_FUNC => writeln!(out, ".type {name}, @function")?,
            elf::STT_OBJECT => writeln!(out, ".type {name}, @object")?,
            elf::STT_TLS => writeln!(out, ".type {name}, @tls_object")?,
            elf::STT_NOTYPE => (),
            _ => return Err("unsupported symbol type".into()),
        }
        if let Some(section) = symbol.section_index() {
            if signature
                && file
                    .section_by_index(section)?
                    .elf_section_header()
                    .sh_type(endian)
                    == elf::SHT_GROUP
            {
                // GAS creates this symbol on the group it synthesizes.
                // No section label is emitted for the original SHT_GROUP.
                continue;
            }
            writeln!(
                out,
                ".set {name}, {prefix}{}+{}",
                section.0,
                symbol.address()
            )?;
        } else if symbol.section() == object::SymbolSection::Absolute {
            writeln!(out, ".set {name}, {}", symbol.address())?;
        } else if symbol.section() == object::SymbolSection::Common {
            // For SHN_COMMON, st_value is the alignment. object::Symbol::address returns zero.
            let directive = if sym.st_type() == elf::STT_TLS {
                ".tls_common"
            } else {
                ".comm"
            };
            writeln!(
                out,
                "{directive} {name}, {}, {}",
                symbol.size(),
                sym.st_value(endian)
            )?;
        } else if !symbol.is_undefined() {
            return Err("unsupported symbol section".into());
        }
        if symbol.size() != 0 {
            writeln!(out, ".size {name}, {}", symbol.size())?;
        }
    }
    // Relocatable links retain COMDAT groups such as the standard
    // library's DW.ref.rust_eh_personality. GAS reconstructs their group
    // and relocation sections from the member's signature.
    let mut groups = std::collections::BTreeMap::new();
    for group in file.comdats() {
        let name = labels
            .get(&group.symbol().0)
            .ok_or("missing COMDAT signature")?;
        for section in group.sections() {
            groups.insert(section.0, name);
        }
    }
    for section in file.sections() {
        let hdr = section.elf_section_header();
        let kind = match hdr.sh_type(endian) {
            elf::SHT_NULL | elf::SHT_SYMTAB | elf::SHT_STRTAB | elf::SHT_RELA | elf::SHT_GROUP => {
                continue;
            }
            // GNU as assigns special types to these names even when
            // the input object used plain PROGBITS for a link_section.
            elf::SHT_PROGBITS => match section.name()? {
                ".init_array" => "init_array",
                ".fini_array" => "fini_array",
                ".preinit_array" => "preinit_array",
                ".bss" | ".tbss" => {
                    if section.data()?.iter().any(|&byte| byte != 0)
                        || section.relocations().next().is_some()
                    {
                        return Err("initialized contents in zero-fill section".into());
                    }
                    "nobits"
                }
                _ => "progbits",
            },
            elf::SHT_NOBITS => "nobits",
            elf::SHT_RISCV_ATTRIBUTES if rv64 => {
                // GAS creates this section from .attribute directives.
                type Header = elf::FileHeader64<object::LittleEndian>;
                let attrs = object::read::elf::AttributesSection::<Header>::new(endian, section.data()?)?;
                let mut vendors = attrs.subsections()?;
                while let Some(vendor) = vendors.next()? {
                    if vendor.vendor() != b"riscv" {
                        return Err("unsupported RISC-V attribute vendor".into());
                    }
                    let mut records = vendor.subsubsections();
                    while let Some(record) = records.next()? {
                        if record.tag() != elf::Tag_File {
                            return Err("unsupported non-file RISC-V attributes".into());
                        }
                        let mut values = record.attributes();
                        while let Some(tag) = values.read_tag()? {
                            if tag % 2 == 0 {
                                writeln!(out, ".attribute {tag}, {}", values.read_integer()?)?;
                            } else {
                                let value = std::str::from_utf8(values.read_string()?)?;
                                writeln!(out, ".attribute {tag}, {}", quote(value)?)?;
                            }
                        }
                    }
                }
                continue;
            }
            elf::SHT_X86_64_UNWIND => "unwind",
            elf::SHT_NOTE => "note",
            elf::SHT_INIT_ARRAY => "init_array",
            elf::SHT_FINI_ARRAY => "fini_array",
            elf::SHT_PREINIT_ARRAY => "preinit_array",
            _ => return Err(format!("unsupported section {}", section.name()?).into()),
        };
        let mut bits = hdr.sh_flags(endian).0;
        let mut flags = String::new();
        for (bit, flag) in [
            (1, 'w'),
            (2, 'a'),
            (4, 'x'),
            (16, 'M'),
            (32, 'S'),
            (512, 'G'),
            (1024, 'T'),
            (0x200000, 'R'),
            (0x80000000, 'e'),
        ] {
            if bits & bit != 0 {
                flags.push(flag);
                bits &= !bit;
            }
        }
        if bits != 0 {
            return Err(format!("unsupported flags in {}", section.name()?).into());
        }
        let id = section.index().0;
        // GNU as reserves .comment with no flags. Keep its producer
        // bytes without requesting string merging on this section.
        if section.name()? == ".comment" && flags == "MS" {
            flags.clear();
        }
        let name = quote(section.name()?)?;
        write!(out, ".section {name},\"{flags}\",@{kind}")?;
        if flags.contains('M') {
            // CLIF can supply zero for .debug_str. GAS needs a nonzero
            // character width for every mergeable string table.
            let size = hdr.sh_entsize(endian);
            if size == 0 && !flags.contains('S') {
                return Err("missing mergeable section entry size".into());
            }
            write!(out, ",{}", size.max(1))?;
        }
        if flags.contains('G') {
            let group = groups
                .get(&id)
                .ok_or("unsupported non-COMDAT section group")?;
            write!(out, ",{group},comdat")?;
        }
        writeln!(
            out,
            ",unique,{id}\n.balign {}\n{prefix}{id}:",
            section.align().max(1)
        )?;
        if kind == "nobits" {
            if section.size() != 0 {
                writeln!(out, ".zero {}", section.size())?;
            }
        } else if arm && flags.contains('x') {
            let data = section.data()?;
            let mut start = 0;
            let mut code = true;
            let mut transitions = mapping.remove(&id).unwrap_or_default();
            transitions.insert(data.len(), false);
            for (end, next_code) in transitions {
                let bytes = data
                    .get(start..end)
                    .ok_or("invalid AArch64 mapping symbol")?;
                if code && start % 4 == 0 && bytes.len() % 4 == 0 {
                    for word in bytes.chunks_exact(4) {
                        writeln!(out, ".inst 0x{:08x}", u32::from_le_bytes(word.try_into()?))?;
                    }
                } else {
                    for byte in bytes {
                        writeln!(out, ".byte 0x{byte:02x}")?;
                    }
                }
                start = end;
                code = next_code;
            }
        } else {
            for chunk in section.data()?.chunks(16) {
                write!(out, ".byte 0x{:02x}", chunk[0])?;
                for b in &chunk[1..] {
                    write!(out, ",0x{b:02x}")?;
                }
                out.push('\n');
            }
        }
        for (offset, reloc) in section.relocations() {
            let target = match reloc.target() {
                RelocationTarget::Symbol(symbol) => labels.get(&symbol.0)
                    .ok_or("unresolved assembler reference")?.as_str(),
                // GNU as emits RELAX and ALIGN records without a symbol.
                RelocationTarget::Absolute if rv64 => "0",
                _ => return Err("unsupported relocation target".into()),
            };
            let RelocationFlags::Elf { r_type } = reloc.flags() else {
                return Err("expected ELF relocation".into());
            };
            macro_rules! names {
                ($($kind:ident),*) => { match r_type {
                    $(elf::$kind => stringify!($kind),)*
                    _ => return Err(format!("unsupported ELF relocation {r_type:?}").into()),
                }}
            }
            let ty = if arm {
                names!(
                    R_AARCH64_ABS64,
                    R_AARCH64_ABS32,
                    R_AARCH64_ABS16,
                    R_AARCH64_PREL64,
                    R_AARCH64_PREL32,
                    R_AARCH64_PREL16,
                    R_AARCH64_MOVW_UABS_G0,
                    R_AARCH64_MOVW_UABS_G0_NC,
                    R_AARCH64_MOVW_UABS_G1,
                    R_AARCH64_MOVW_UABS_G1_NC,
                    R_AARCH64_MOVW_UABS_G2,
                    R_AARCH64_MOVW_UABS_G2_NC,
                    R_AARCH64_MOVW_UABS_G3,
                    R_AARCH64_LD_PREL_LO19,
                    R_AARCH64_ADR_PREL_LO21,
                    R_AARCH64_ADR_PREL_PG_HI21,
                    R_AARCH64_ADR_PREL_PG_HI21_NC,
                    R_AARCH64_ADD_ABS_LO12_NC,
                    R_AARCH64_LDST8_ABS_LO12_NC,
                    R_AARCH64_LDST16_ABS_LO12_NC,
                    R_AARCH64_LDST32_ABS_LO12_NC,
                    R_AARCH64_LDST64_ABS_LO12_NC,
                    R_AARCH64_LDST128_ABS_LO12_NC,
                    R_AARCH64_TSTBR14,
                    R_AARCH64_CONDBR19,
                    R_AARCH64_JUMP26,
                    R_AARCH64_CALL26,
                    R_AARCH64_ADR_GOT_PAGE,
                    R_AARCH64_LD64_GOT_LO12_NC,
                    R_AARCH64_GOT_LD_PREL19,
                    R_AARCH64_TLSIE_ADR_GOTTPREL_PAGE21,
                    R_AARCH64_TLSIE_LD64_GOTTPREL_LO12_NC,
                    R_AARCH64_TLSLE_MOVW_TPREL_G2,
                    R_AARCH64_TLSLE_MOVW_TPREL_G1,
                    R_AARCH64_TLSLE_MOVW_TPREL_G1_NC,
                    R_AARCH64_TLSLE_MOVW_TPREL_G0,
                    R_AARCH64_TLSLE_MOVW_TPREL_G0_NC,
                    R_AARCH64_TLSLE_ADD_TPREL_LO12,
                    R_AARCH64_TLSLE_ADD_TPREL_HI12,
                    R_AARCH64_TLSLE_ADD_TPREL_LO12_NC,
                    R_AARCH64_TLSDESC_ADR_PAGE21,
                    R_AARCH64_TLSDESC_LD64_LO12,
                    R_AARCH64_TLSDESC_ADD_LO12,
                    R_AARCH64_TLSDESC_CALL
                )
            } else if rv64 {
                names!(
                    R_RISCV_NONE, R_RISCV_32, R_RISCV_64, R_RISCV_32_PCREL,
                    R_RISCV_BRANCH, R_RISCV_JAL, R_RISCV_CALL, R_RISCV_CALL_PLT,
                    R_RISCV_GOT_HI20, R_RISCV_TLS_GOT_HI20, R_RISCV_TLS_GD_HI20,
                    R_RISCV_PCREL_HI20, R_RISCV_PCREL_LO12_I, R_RISCV_PCREL_LO12_S,
                    R_RISCV_HI20, R_RISCV_LO12_I, R_RISCV_LO12_S, R_RISCV_TPREL_HI20,
                    R_RISCV_TPREL_LO12_I, R_RISCV_TPREL_LO12_S, R_RISCV_TPREL_ADD,
                    R_RISCV_ADD8, R_RISCV_ADD16, R_RISCV_ADD32, R_RISCV_ADD64,
                    R_RISCV_SUB8, R_RISCV_SUB16, R_RISCV_SUB32, R_RISCV_SUB64,
                    R_RISCV_ALIGN, R_RISCV_RVC_BRANCH, R_RISCV_RVC_JUMP, R_RISCV_RELAX,
                    R_RISCV_SUB6, R_RISCV_SET6, R_RISCV_SET8, R_RISCV_SET16, R_RISCV_SET32,
                    R_RISCV_SET_ULEB128, R_RISCV_SUB_ULEB128
                )
            } else {
                names!(
                    R_X86_64_64,
                    R_X86_64_PC32,
                    R_X86_64_GOT32,
                    R_X86_64_PLT32,
                    R_X86_64_GOTPCREL,
                    R_X86_64_32,
                    R_X86_64_32S,
                    R_X86_64_16,
                    R_X86_64_PC16,
                    R_X86_64_8,
                    R_X86_64_PC8,
                    R_X86_64_DTPOFF64,
                    R_X86_64_TPOFF64,
                    R_X86_64_TLSGD,
                    R_X86_64_TLSLD,
                    R_X86_64_DTPOFF32,
                    R_X86_64_GOTTPOFF,
                    R_X86_64_TPOFF32,
                    R_X86_64_PC64,
                    R_X86_64_GOTOFF64,
                    R_X86_64_GOTPC32,
                    R_X86_64_SIZE32,
                    R_X86_64_SIZE64,
                    R_X86_64_GOTPC32_TLSDESC,
                    R_X86_64_TLSDESC_CALL,
                    R_X86_64_GOTPCRELX,
                    R_X86_64_REX_GOTPCRELX
                )
            };
            writeln!(
                out,
                ".reloc {prefix}{id}+{offset}, {ty}, {target}{:+}",
                reloc.addend()
            )?;
        }
    }
    let mut command = std::process::Command::new(objdump);
    command.arg("-dr");
    if !arm && !rv64 {
        command.arg("-Mintel");
    }
    let dump = command.arg(std::path::absolute(input)?).output()?;
    if !dump.status.success() {
        return Err("objdump failed".into());
    }
    for line in String::from_utf8_lossy(&dump.stdout).lines().skip(3) {
        writeln!(out, "# {} ", line.escape_default())?;
    }
    std::fs::write(output, out)?;
    Ok(())
}
