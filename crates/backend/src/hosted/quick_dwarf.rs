//! DWARF v4 line tables for Quick. The adapter returns code bytes with no
//! instruction map, so each leaf gets one range at its definition line.
//! A CU per leaf avoids assuming contiguous text after --gc-sections.
use object::write::{Object, Relocation, SectionId};
use object::{RelocationEncoding, RelocationFlags, RelocationKind, SectionKind};
use std::io;

pub(super) struct Sections {
    abbrev: SectionId,
    info: SectionId,
    line: SectionId,
}

// Abbreviation 1: DW_TAG_compile_unit, no children.
const ABBREV: &[u8] = &[
    1, 0x11, 0, 0x10, 0x17, // DW_AT_stmt_list: sec_offset
    0x11, 0x01, // DW_AT_low_pc: addr
    0x12, 0x07, // DW_AT_high_pc: data8 (size)
    0x13, 0x05, // DW_AT_language: data2
    0x1b, 0x08, // DW_AT_comp_dir: string
    0x03, 0x08, // DW_AT_name: string
    0, 0, 0,
];

fn relocate(
    obj: &mut Object<'_>,
    from: SectionId,
    offset: u64,
    to: SectionId,
    addend: i64,
    size: u8,
) -> io::Result<()> {
    let symbol = obj.section_symbol(to);
    obj.add_relocation(
        from,
        Relocation {
            offset,
            symbol,
            addend,
            flags: RelocationFlags::Generic {
                kind: RelocationKind::Absolute,
                encoding: RelocationEncoding::Generic,
                size,
            },
        },
    )
    .map_err(io::Error::other)
}

// Both deltas are nonnegative. DW_LNS_advance_line uses signed LEB128,
// so bit 6 must be zero in the final byte of its operand.
fn delta(buf: &mut Vec<u8>, mut value: usize, signed: bool) {
    while value >= if signed { 64 } else { 128 } {
        buf.push(value as u8 | 0x80);
        value >>= 7;
    }
    buf.push(value as u8);
}

fn append(obj: &mut Object<'_>, section: SectionId, mut record: Vec<u8>) -> u64 {
    let len = (record.len() - 4) as u32;
    record[..4].copy_from_slice(&len.to_le_bytes());
    obj.append_section_data(section, &record, 1)
}

impl Sections {
    pub(super) fn new(obj: &mut Object<'_>) -> Self {
        let mut add = |name: &[u8]| obj.add_section(Vec::new(), name.to_vec(), SectionKind::Debug);
        let sections = Self {
            abbrev: add(b".debug_abbrev"),
            info: add(b".debug_info"),
            line: add(b".debug_line"),
        };
        obj.append_section_data(sections.abbrev, ABBREV, 1);
        sections
    }

    pub(super) fn add(
        &self,
        obj: &mut Object<'_>,
        text: SectionId,
        dir: &[u8],
        file: &[u8],
        line: usize,
    ) -> io::Result<()> {
        let size = obj.section(text).data().len();
        let mut program = vec![
            0, 0, 0, 0, 4, 0, 0, 0, 0, 0, // length, version, header length
            1, 1, 1, 0xfb, 14,
            13, // min instruction, max ops, is_stmt, line base/range and opcode base
            0, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0, 1, // DWARF v4 standard opcode lengths
            0, // no include directories
        ];
        program.extend_from_slice(file);
        program.extend([0, 0, 0, 0, 0]); // NUL, directory index, mtime, size, end of files
        let header_len = (program.len() - 10) as u32;
        program[6..10].copy_from_slice(&header_len.to_le_bytes());
        program.extend([0, 9, 2]); // DW_LNE_set_address
        let address = program.len() as u64;
        program.extend([0; 8]);
        program.push(3); // DW_LNS_advance_line
        delta(&mut program, line - 1, true);
        program.extend([1, 2]); // DW_LNS_copy, DW_LNS_advance_pc
        delta(&mut program, size, false);
        program.extend([0, 1, 1]); // DW_LNE_end_sequence
        let stmt = append(obj, self.line, program);
        relocate(obj, self.line, stmt + address, text, 0, 64)?;

        let mut cu = vec![0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 8, 1]; // length, v4, abbrev, address size, abbrev code
        cu.extend([0; 12]); // stmt_list and low_pc
        cu.extend((size as u64).to_le_bytes());
        cu.extend([0x1c, 0]); // DW_LANG_Rust
        cu.extend_from_slice(dir);
        cu.push(0);
        cu.extend_from_slice(file);
        cu.push(0);
        let base = append(obj, self.info, cu);
        relocate(obj, self.info, base + 6, self.abbrev, 0, 32)?;
        relocate(obj, self.info, base + 12, self.line, stmt as i64, 32)?;
        relocate(obj, self.info, base + 16, text, 0, 64)
    }
}
