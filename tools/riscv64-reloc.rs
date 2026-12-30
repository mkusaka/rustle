// The pinned RISC-V emitter uses an uncompressed AUIPC+LD pair for GOT
// addresses, including function pointers. Change only these pairs, keeping
// TLS, calls, branch offsets and unwind information intact.
#[derive(Clone, Copy)]
enum RustleRv64Model {
    Small,
    Medium,
}

impl ObjectModule {
    /// Use absolute medlow or PC-relative medany addresses in RV64 static code.
    pub fn rustle_rv64_static(mut self, small: bool) -> Self {
        self.rustle_rv64_model = Some(if small {
            RustleRv64Model::Small
        } else {
            RustleRv64Model::Medium
        });
        self
    }
}

fn rustle_rv64_got(r: &ObjectRelocRecord) -> bool {
    matches!(
        r.flags,
        RelocationFlags::Elf {
            r_type: elf::R_RISCV_GOT_HI20
        }
    )
}

fn rustle_rv64_address_pairs(
    model: RustleRv64Model,
    func: FuncId,
    bytes: &mut [u8],
    relocs: &mut [ObjectRelocRecord],
) -> Result<(), ModuleError> {
    let invalid = || ModuleError::Backend(anyhow!("unexpected Cranelift RV64 GOT address pair"));
    let mut input = relocs.iter_mut();
    while let Some(high) = input.next() {
        if !rustle_rv64_got(high) {
            continue;
        }
        let low = input.next().ok_or_else(invalid)?;
        let start = high.offset as usize;
        if start % 2 != 0
            || high.addend != 0
            || low.addend != 0
            || low.offset as usize != start + 4
            || !matches!(low.name, ModuleRelocTarget::FunctionOffset(id, pos)
                if id == func && pos == high.offset)
            || !matches!(
                low.flags,
                RelocationFlags::Elf {
                    r_type: elf::R_RISCV_PCREL_LO12_I
                }
            )
        {
            return Err(invalid());
        }
        let code = bytes.get_mut(start..start + 8).ok_or_else(invalid)?;
        let rd = (u32::from(code[0]) >> 7) | (u32::from(code[1] & 0xf) << 1);
        let dst = rd << 7;
        let regs = dst | (rd << 15);
        if rd == 0
            || code[..4] != (dst | 0x17).to_le_bytes()
            || code[4..] != (regs | 0x3003).to_le_bytes()
        {
            return Err(invalid());
        }
        // Replace LD by ADDI, retaining rd as both source and destination.
        code[4..].copy_from_slice(&(regs | 0x13).to_le_bytes());
        match model {
            RustleRv64Model::Medium => {
                // PCREL_LO12_I continues to point to the AUIPC label.
                high.flags = RelocationFlags::Elf {
                    r_type: elf::R_RISCV_PCREL_HI20,
                };
            }
            RustleRv64Model::Small => {
                // LUI+ADDI relocations both name the target symbol.
                code[..4].copy_from_slice(&(dst | 0x37).to_le_bytes());
                high.flags = RelocationFlags::Elf {
                    r_type: elf::R_RISCV_HI20,
                };
                low.flags = RelocationFlags::Elf {
                    r_type: elf::R_RISCV_LO12_I,
                };
                low.name = high.name.clone();
            }
        }
    }
    Ok(())
}
