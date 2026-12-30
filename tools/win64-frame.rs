// The pinned Cranelift versions leave out the fixed storage and outgoing
// call area in their Win64 save offsets. Use CLIF's register and code-offset
// records, but verify every store and read the actual RSP displacement.
// Use RSP-based codes above the largest encodable RBP offset. Outline
// probes leave RSP intact while the platform helper touches guard pages.
fn win64_frame(code: &[u8], frame: u32, raw: &[u8]) -> Option<Vec<u8>> {
    if frame % 16 != 0 || !code.starts_with(&[0x55, 0x48, 0x89, 0xe5]) {
        return None;
    }
    let mut pos = 4;
    // MOV EAX,frame / CALL __chkstk. The caller already pushed
    // its setup area before this probe.
    if let [0xb8, a, b, c, d, 0xe8, 0, 0, 0, 0, ..] = &code[4..] {
        let checked = u32::from_le_bytes([*a, *b, *c, *d]);
        if checked < 4096 || checked != frame {
            return None;
        }
        pos += 10;
    }
    let start = pos + match (frame, &code[usize::from(pos)..]) {
        (0, _) => 0,
        (n, [0x48, 0x83, 0xec, m, ..]) if n < 128 && *m == n as u8 => 4,
        (n, [0x48, 0x81, 0xec, a, b, c, d, ..])
            if u32::from_le_bytes([*a, *b, *c, *d]) == n => 7,
        _ => return None,
    };
    let nodes = raw.get(4..4 + usize::from(*raw.get(2)?) * 2)?;
    let saves = nodes.strip_suffix(&[pos, 3, 1, 0x50])?;
    if saves.len() % 4 != 0 {
        return None;
    }
    let fp = if frame <= 240 { frame as u8 | 5 } else { 0 };
    let mut result = vec![1, start, 0, fp];
    let mut pos = start as usize;
    // Walk the stores in execution order, then reverse the complete
    // records (including each variable-length operand) for UNWIND_INFO.
    let mut records = Vec::new();
    for node in saves.chunks_exact(4).rev() {
        let end = usize::from(node[0]);
        let reg = node[1] >> 4;
        let xmm = node[1] & 15 == 8;
        if !matches!(node[1] & 15, 4 | 8) || (xmm && reg < 6) {
            return None;
        }
        result[1] = node[0];
        let bytes = code.get(pos..end)?;
        let disp = match (xmm, reg >= 8) {
            (false, false) => bytes.strip_prefix(&[0x48, 0x89])?,
            (false, true) => bytes.strip_prefix(&[0x4c, 0x89])?,
            (true, false) => bytes.strip_prefix(&[0xf3, 0x0f, 0x7f])?,
            (true, true) => bytes.strip_prefix(&[0xf3, 0x44, 0x0f, 0x7f])?,
        };
        let mode = (reg % 8) << 3 | 4;
        let offset = match disp {
            [m, 0x24] if *m == mode => 0,
            [m, 0x24, d] if *m == mode | 0x40 && *d < 128 => u32::from(*d),
            [m, 0x24, a, b, c, d] if *m == mode | 0x80 => u32::from_le_bytes([*a, *b, *c, *d]),
            _ => return None,
        };
        let width = if xmm { 16 } else { 8 };
        if offset % width != 0 || offset.checked_add(width)? > frame {
            return None;
        }
        let mut record = vec![node[0], node[1]];
        if let Ok(scaled) = u16::try_from(offset / width) {
            record.extend(scaled.to_le_bytes());
        } else {
            // SAVE_NONVOL_FAR and SAVE_XMM128_FAR take byte offsets.
            record[1] |= 1;
            record.extend(offset.to_le_bytes());
        }
        records.push(record);
        pos = end;
    }
    result.extend(records.into_iter().rev().flatten());
    // At the end of SUB, RBP = RSP + frame. Restore RSP from RBP
    // before undoing the allocation and popping the caller's RBP.
    if fp != 0 {
        result.extend([start, 3]);
    }
    if frame > 524280 {
        result.extend([start, 0x11]);
        result.extend(frame.to_le_bytes());
    } else if frame > 128 {
        result.extend([start, 1]);
        result.extend(((frame / 8) as u16).to_le_bytes());
    } else if frame > 0 {
        result.extend([start, ((frame / 8 - 1) as u8) << 4 | 2]);
    }
    result.extend([1, 0x50]);
    result[2] = ((result.len() - 4) / 2) as u8;
    result.resize(result.len().next_multiple_of(4), 0);
    Some(result)
}

fn emit_win64_frames(product: &mut ObjectProduct, frames: Vec<(FuncId, u32, Vec<u8>)>) {
    use cranelift_object::object::{SectionKind, RelocationFlags, pe, write::Relocation};
    let obj = &mut product.object;
    let pdata = obj.add_section(Vec::new(), b".pdata".to_vec(), SectionKind::ReadOnlyData);
    let xdata = obj.add_section(Vec::new(), b".xdata".to_vec(), SectionKind::ReadOnlyData);
    let info = obj.section_symbol(xdata);
    for (id, length, record) in frames {
        let symbol = product.function_symbol(id);
        let obj = &mut product.object;
        let offset = obj.append_section_data(xdata, &record, 4);
        let mut entry = [0; 12];
        entry[4..8].copy_from_slice(&length.to_le_bytes());
        entry[8..].copy_from_slice(&u32::try_from(offset).unwrap().to_le_bytes());
        let pos = obj.append_section_data(pdata, &entry, 4);
        for (offset, symbol) in [(pos, symbol), (pos + 4, symbol), (pos + 8, info)] {
            obj.add_relocation(pdata, Relocation {
                offset, symbol, addend: 0,
                flags: RelocationFlags::Coff { typ: pe::IMAGE_REL_AMD64_ADDR32NB },
            }).unwrap();
        }
    }
}

impl UnwindContext {
    // The COFF vectorcall entry has exactly one prologue operation,
    // sub rsp,imm32, followed by a fixed frame until add rsp,imm32; ret.
    pub(crate) fn add_win64_entry(&mut self, id: FuncId, length: u32, frame: u32) {
        assert_eq!(frame % 16, 8);
        // MOV EAX,frame / CALL __chkstk preserves RSP. Register the
        // allocation only at the end of the following SUB instruction.
        let end = if frame >= 4096 { 17 } else { 7 };
        let record = if frame <= 128 {
            vec![1, end, 1, 0, end, (((frame / 8) as u8 - 1) << 4) | 2, 0, 0]
        } else if let Ok(slots) = u16::try_from(frame / 8) {
            let [lo, hi] = slots.to_le_bytes();
            vec![1, end, 2, 0, end, 1, lo, hi]
        } else {
            let [a, b, c, d] = frame.to_le_bytes();
            vec![1, end, 3, 0, end, 0x11, a, b, c, d, 0, 0]
        };
        self.win64.push((id, length, record));
    }
}
