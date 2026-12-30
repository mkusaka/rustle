// ARM64 PE section layout, see Microsoft ARM64 exception handling.
// Reuse CLIF's register-save and stack allocation encoders. Prologues
// establish x29, whereas returns restore SP with post-indexed loads.
impl UnwindInfo {
    fn rustle_program(&self) -> Vec<u8> {
        let mut bytes = alloc::vec![0; usize::from(self.rustle_code_bytes())];
        self.emit(&mut bytes);
        bytes.push(0xe4); // end
        bytes
    }

    // A Windows ARM64 unwind opcode corresponds to one instruction.
    // During the probe sequence x29 already points at the saved FP/LR.
    // The set_fp unwind operation recovers SP even mid-probe.
    fn rustle_prologue(&self, size: u32) -> Option<Vec<u8>> {
        if size % 4 != 0 || size / 4 > 1020 {
            return None;
        }
        let mut program = Vec::new();
        let mut end = size;
        for (op, &offset) in self.unwind_codes.iter().zip(&self.rustle_offsets).rev() {
            if offset > end || offset < 4 || offset % 4 != 0 {
                return None;
            }
            let gap = (end - offset) / 4;
            program.resize(program.len() + gap as usize, 0xe3); // nop
            let one = Self { unwind_codes: alloc::vec![op.clone()], rustle_offsets: Vec::new() };
            let len = program.len();
            program.resize(len + usize::from(one.rustle_code_bytes()), 0);
            one.emit(&mut program[len..]);
            end = offset - 4;
        }
        program.resize(program.len() + (end / 4) as usize, 0xe3);
        program.push(0xe4);
        Some(program)
    }

    /// Encode one ordinary ARM64 frame. The first range records prologue
    /// and body lengths, followed by explicit epilogue spans in code order.
    pub fn rustle_xdata(&self, ranges: &[(u32, u32)]) -> Option<Vec<u8>> {
        let (&(prologue, body), scopes) = ranges.split_first()?;
        if self.unwind_codes.is_empty() || body == 0 || body >= 1 << 20
            || body % 4 != 0 || scopes.len() > u16::MAX as usize
            || prologue > body || self.rustle_offsets.len() != self.unwind_codes.len()
        {
            // Larger code bodies need multiple runtime function records.
            return None;
        }
        let mut codes = self.rustle_prologue(prologue)?;
        let index = codes.len() as u32;
        if !scopes.is_empty() {
            let mut epilogue = self.clone();
            epilogue.unwind_codes.retain(|code| !matches!(code, UnwindCode::SetFp));
            let length = scopes[0].1.checked_sub(scopes[0].0)?;
            let extra = (length / 4).checked_sub(epilogue.unwind_codes.len() as u32 + 1)?;
            // A non-immediate SP increment first loads its amount into a
            // scratch register. These instructions precede the actual add.
            if length % 4 != 0 || extra > 4 || (extra > 0 && !matches!(
                epilogue.unwind_codes.last(), Some(UnwindCode::AllocM { .. } | UnwindCode::AllocL { .. })
            )) {
                return None;
            }
            codes.resize(codes.len() + extra as usize, 0xe3);
            if scopes.iter().any(|&(start, end)| {
                start % 4 != 0 || start < prologue || end > body
                    || end.checked_sub(start) != Some(length)
            }) {
                return None;
            }
            codes.extend(epilogue.rustle_program());
        }
        let words = codes.len().div_ceil(4);
        if words > 255 || index > 1023 {
            return None;
        }
        codes.resize(words * 4, 0xe3); // nop
        let mut data = Vec::new();
        let count = scopes.len() as u32;
        if count > 31 || words > 31 {
            data.extend((body / 4).to_le_bytes());
            data.extend((count | ((words as u32) << 16)).to_le_bytes());
        } else {
            data.extend(((body / 4) | (count << 22) | ((words as u32) << 27)).to_le_bytes());
        }
        for &(start, _) in scopes {
            data.extend(((start / 4) | (index << 22)).to_le_bytes());
        }
        data.extend(codes);
        Some(data)
    }
}
