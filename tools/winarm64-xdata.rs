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

    /// Encode one ordinary ARM64 frame. The first range records prologue
    /// and body lengths, followed by explicit epilogue spans in code order.
    pub fn rustle_xdata(&self, ranges: &[(u32, u32)]) -> Option<Vec<u8>> {
        let (&(prologue, body), scopes) = ranges.split_first()?;
        if self.unwind_codes.is_empty() || body == 0 || body >= 1 << 20
            || body % 4 != 0 || scopes.len() > u16::MAX as usize
            || prologue as usize != 4 * self.unwind_codes.len()
        {
            // Large functions need chained records. An expanded probe or
            // multi-instruction SP adjustment needs extra unwind codes.
            return None;
        }
        let mut codes = self.rustle_program();
        let index = codes.len() as u32;
        if !scopes.is_empty() {
            let mut epilogue = self.clone();
            epilogue.unwind_codes.retain(|code| !matches!(code, UnwindCode::SetFp));
            let length = (epilogue.unwind_codes.len() as u32 + 1) * 4;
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
