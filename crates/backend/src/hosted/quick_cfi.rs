//! Quick reports the end of its prologue and every epilogue start
//! after outlining and jump relaxation. Decode only those boundaries.
//! An immediate or a jump displacement can contain a complete fake ret.
use object::write::{Object, Relocation, SectionId};
use object::{RelocationFlags, SectionKind, elf};
use std::io;

const CIE: &[u8] = &[
    20, 0, 0, 0, 0, 0, 0, 0, // length and CIE id
    1, b'z', b'R', 0, 1, 0x78, 16, // version, augmentation, alignment +1/-8, RIP
    1, 0x1b, // pcrel | sdata4
    0x0c, 7, 8, // CFA = rsp + 8
    0x90, 1, 0, 0, // RIP at CFA-8 and two nops
];

#[derive(Default)]
struct Rows {
    pc: usize,
    data: Vec<u8>,
}

impl Rows {
    fn advance(&mut self, pc: usize) {
        let delta = pc - self.pc;
        if delta > 63 {
            self.data.push(4); // DW_CFA_advance_loc4
            self.data.extend((delta as u32).to_le_bytes());
        } else if delta != 0 {
            self.data.push(0x40 | delta as u8);
        }
        self.pc = pc;
    }

    fn cfa(&mut self, pc: usize, mut offset: u32) {
        self.advance(pc);
        self.data.push(0x0e); // DW_CFA_def_cfa_offset
        while offset >= 128 {
            self.data.push(offset as u8 | 0x80);
            offset >>= 7;
        }
        self.data.push(offset as u8);
    }
}

fn word(data: &[u8]) -> Option<u32> {
    Some(u32::from_le_bytes(data.get(..4)?.try_into().ok()?))
}

pub(crate) fn decode(packet: &[u8]) -> Option<(&[u8], Vec<u8>)> {
    let header = packet.strip_prefix(b"CFI1")?;
    let body = word(header)? as usize;
    let count = word(&header[4..])? as usize;
    let (offsets, code) = header[8..].split_at_checked(count.checked_mul(4)?)?;
    if code.is_empty() || code.len() > i32::MAX as usize || body >= code.len() {
        return None;
    }
    let mut returns = offsets
        .as_chunks::<4>()
        .0
        .iter()
        .map(|bytes| u32::from_le_bytes(*bytes) as usize)
        .collect::<Vec<_>>();
    // Cold blocks need not retain emission order.
    returns.sort_unstable();
    let mut rows = Rows::default();
    let mut saved = Vec::new();
    let mut cfa = 8;
    let mut start = &code[..body];
    // Rattle's emit/frame.rt saves these registers in order. DWARF
    // numbers RBP as 6, although x86 push/pop encode it as 5.
    let registers: [(&[u8], &[u8], u8); 4] = [
        (&[0x53], &[0x5b], 3),
        (&[0x55], &[0x5d], 6),
        (&[0x41, 0x54], &[0x41, 0x5c], 12),
        (&[0x41, 0x55], &[0x41, 0x5d], 13),
    ];
    for (push, pop, reg) in registers {
        if let Some(rest) = start.strip_prefix(push) {
            start = rest;
            cfa += 8;
            rows.cfa(body - start.len(), cfa);
            rows.data.extend([0x80 | reg, (cfa / 8) as u8]);
            saved.push((pop, reg));
        }
    }
    // Stack-checked frames require a runtime relocation and never reach
    // the hosted adapter. Accept only Quick's immediate sub/add rsp pair.
    let allocation = match start {
        [] => 0,
        [0x48, 0x83, 0xec, n @ 1..=127] => u32::from(*n),
        [0x48, 0x81, 0xec, imm @ ..] if imm.len() == 4 => {
            let size = word(imm)?;
            if !(128..=i32::MAX as u32).contains(&size) {
                return None;
            }
            size
        }
        _ => return None,
    };
    let mut leave = start.to_vec();
    if allocation != 0 {
        if !allocation.is_multiple_of(8) {
            return None;
        }
        rows.cfa(body, cfa + allocation);
        leave[2] = 0xc4;
    }
    let adjust = leave.len();
    for (pop, _) in saved.iter().rev() {
        leave.extend_from_slice(pop);
    }
    leave.push(0xc3);
    let mut end = body;
    for pc in returns {
        if pc < end || !code.get(pc..)?.starts_with(&leave) {
            return None;
        }
        end = pc + leave.len();
        if body == 0 {
            continue;
        }
        if end < code.len() {
            rows.advance(pc);
            rows.data.push(0x0a); // DW_CFA_remember_state
        }
        let mut at = pc + adjust;
        let mut offset = cfa;
        if adjust != 0 {
            rows.cfa(at, offset);
        }
        for (pop, reg) in saved.iter().rev() {
            at += pop.len();
            offset -= 8;
            rows.cfa(at, offset);
            rows.data.extend([8, *reg]); // DW_CFA_same_value
        }
        if end < code.len() {
            rows.advance(end);
            rows.data.push(0x0b); // DW_CFA_restore_state for the next block
        }
    }
    Some((code, rows.data))
}

pub(super) fn append(
    obj: &mut Object<'_>,
    frames: &mut Option<SectionId>,
    text: SectionId,
    instructions: Vec<u8>,
) -> io::Result<()> {
    let section = *frames.get_or_insert_with(|| {
        let id = obj.add_section(Vec::new(), b".eh_frame".to_vec(), SectionKind::ReadOnlyData);
        obj.append_section_data(id, CIE, 8);
        id
    });
    let start = obj.section(section).data().len();
    let back = u32::try_from(start + 4).map_err(io::Error::other)?;
    let size = u32::try_from(obj.section(text).data().len()).map_err(io::Error::other)?;
    let mut fde = vec![0; 4];
    fde.extend(back.to_le_bytes());
    fde.extend([0; 4]); // PC-relative initial location
    fde.extend(size.to_le_bytes());
    fde.push(0); // no FDE augmentation
    fde.extend(instructions);
    fde.resize(fde.len().next_multiple_of(8), 0);
    let len = u32::try_from(fde.len() - 4).map_err(io::Error::other)?;
    fde[..4].copy_from_slice(&len.to_le_bytes());
    let offset = obj.append_section_data(section, &fde, 8);
    let symbol = obj.section_symbol(text);
    obj.add_relocation(
        section,
        Relocation {
            offset: offset + 8,
            symbol,
            addend: 0,
            flags: RelocationFlags::Elf {
                r_type: elf::R_X86_64_PC32,
            },
        },
    )
    .map_err(io::Error::other)
}
