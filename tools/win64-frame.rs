// The pinned Cranelift versions leave out the fixed storage and outgoing
// call area in their Win64 save offsets. Use CLIF's register and code-offset
// records, but verify every store and read the actual RSP displacement.
// Only describe canonical push/mov/sub frames with encodable RBP offsets.
fn win64_frame(code: &[u8], frame: u32, raw: &[u8]) -> Option<Vec<u8>> {
    if frame > 240 || frame % 16 != 0 || !code.starts_with(&[0x55, 0x48, 0x89, 0xe5]) {
        return None;
    }
    let start = match (frame, &code[4..]) {
        (0, _) => 4,
        (n, [0x48, 0x83, 0xec, m, ..]) if n < 128 && *m == n as u8 => 8,
        (n, [0x48, 0x81, 0xec, m, 0, 0, 0, ..]) if *m == n as u8 => 11,
        _ => return None,
    };
    let nodes = raw.get(4..4 + usize::from(*raw.get(2)?) * 2)?;
    let saves = nodes.strip_suffix(&[4, 3, 1, 0x50])?;
    if saves.len() % 4 != 0 {
        return None;
    }
    let mut result = vec![1, start, 0, frame as u8 | 5];
    let mut pos = start as usize;
    // CLIF lists the most recent save first, as required by UNWIND_INFO.
    for entry in saves.chunks_exact(4) {
        let [end, op, _, _] = *entry else { return None };
        let reg = op >> 4;
        let xmm = op & 15 == 8;
        result.extend([end, op, 0, 0]);
        result[1] = result[1].max(end);
        if !matches!(op & 15, 4 | 8) || (xmm && reg < 6) {
            return None;
        }
    }
    for node in result[4..].chunks_exact_mut(4).rev() {
        let end = usize::from(node[0]);
        let reg = node[1] >> 4;
        let xmm = node[1] & 15 == 8;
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
            [m, 0x24, d] if *m == mode | 0x40 && *d < 128 => *d,
            [m, 0x24, d, 0, 0, 0] if *m == mode | 0x80 => *d,
            _ => return None,
        };
        let width = if xmm { 16 } else { 8 };
        if offset % width != 0 || u32::from(offset) + u32::from(width) > frame {
            return None;
        }
        node[2] = offset / width;
        pos = end;
    }
    // At the end of SUB, RBP = RSP + frame. Restore RSP from RBP
    // before undoing the allocation and popping the caller's RBP.
    result.extend([start, 3]);
    if frame > 128 {
        result.extend([start, 1, (frame / 8) as u8, 0]);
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
