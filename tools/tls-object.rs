// Included in the staged cranelift-object backend. Both normal functions and
// Rustle functions with extra entry bytes reach define_function_inner.
#[derive(Clone, Copy)]
enum RustleTls {
    Static,
    Descriptor,
    LocalDynamic,
    InitialExec,
    LocalExec,
}

impl ObjectModule {
    /// Select executable TLS by symbol binding in static relocation mode.
    pub fn rustle_static_tls(mut self) -> Self {
        self.rustle_tls = Some(RustleTls::Static);
        self
    }

    /// Select ELF TLSDESC for x86-64 and RV64 dynamic TLS references.
    pub fn rustle_tlsdesc(mut self) -> Self {
        self.rustle_tls = Some(RustleTls::Descriptor);
        self
    }

    /// Select the x86-64 ELF local-dynamic model for nonpreemptible TLS.
    pub fn rustle_local_dynamic(mut self) -> Self {
        self.rustle_tls = Some(RustleTls::LocalDynamic);
        self
    }

    /// Select the ELF initial-exec TLS sequence for this object.
    pub fn rustle_initial_exec(mut self) -> Self {
        self.rustle_tls = Some(RustleTls::InitialExec);
        self
    }

    /// Select the ELF local-exec TLS sequence for this object.
    pub fn rustle_local_exec(mut self) -> Self {
        self.rustle_tls = Some(RustleTls::LocalExec);
        self
    }
}

// A static executable can encode a TP offset for its own definitions.
// Imports may come from a DSO or another codegen unit, so use a GOT
// offset for those and for weak symbols until the linker resolves them.
fn rustle_symbol_tls(
    model: RustleTls,
    declarations: &ModuleDeclarations,
    name: &ModuleRelocTarget,
) -> Result<RustleTls, ModuleError> {
    if !matches!(model, RustleTls::Static) {
        return Ok(model);
    }
    if !matches!(name, ModuleRelocTarget::User { namespace: 1, .. }) {
        return Err(ModuleError::Backend(anyhow!("expected a static TLS symbol")));
    }
    let decl = declarations.get_data_decl(DataId::from_name(name));
    if !decl.tls {
        return Err(ModuleError::Backend(anyhow!("expected a TLS data declaration")));
    }
    Ok(match decl.linkage {
        Linkage::Local | Linkage::Hidden | Linkage::Export => RustleTls::LocalExec,
        _ => RustleTls::InitialExec,
    })
}

fn rustle_is_tlsgd(record: &ObjectRelocRecord) -> bool {
    matches!(record.flags, RelocationFlags::Elf { r_type: elf::R_X86_64_TLSGD | elf::R_AARCH64_TLSDESC_ADR_PAGE21 })
}

fn rustle_relax_tls(
    model: RustleTls,
    declarations: &ModuleDeclarations,
    bytes: &mut [u8],
    relocs: Vec<ObjectRelocRecord>,
) -> Result<Vec<ObjectRelocRecord>, ModuleError> {
    // The pinned x64 emitter guarantees this exact 16-byte linker template,
    // with a TLSGD reference at +4 and a PLT32 libcall at +12. Keep RAX,
    // all following offsets and the original conservative call clobbers.
    const GD: [u8; 16] = [
        0x66, 0x48, 0x8d, 0x3d, 0, 0, 0, 0, 0x66, 0x66, 0x48, 0xe8, 0, 0, 0, 0,
    ];
    let invalid = || ModuleError::Backend(anyhow!("unexpected Cranelift x86-64 TLSGD sequence"));
    let mut out = Vec::with_capacity(relocs.len());
    let mut input = relocs.into_iter();
    while let Some(mut tls) = input.next() {
        if !rustle_is_tlsgd(&tls) {
            out.push(tls);
            continue;
        }
        let model = rustle_symbol_tls(model, declarations, &tls.name)?;
        if matches!(tls.flags, RelocationFlags::Elf { r_type: elf::R_AARCH64_TLSDESC_ADR_PAGE21 }) {
            rustle_relax_arm_tls(model, bytes, tls, &mut input, &mut out)?;
            continue;
        }
        let mut call = input.next().ok_or_else(invalid)?;
        let start = tls.offset.checked_sub(4).ok_or_else(invalid)? as usize;
        if tls.addend != -4
            || !matches!(tls.name, ModuleRelocTarget::User { namespace: 1, .. })
            || call.offset as usize != start + 12
            || call.addend != -4
            || !matches!(call.name, ModuleRelocTarget::LibCall(ir::LibCall::ElfTlsGetAddr))
            || !matches!(
                call.flags,
                RelocationFlags::Generic {
                    kind: RelocationKind::PltRelative,
                    encoding: RelocationEncoding::X86Branch,
                    size: 32,
                }
            )
        {
            return Err(invalid());
        }
        let len = if matches!(model, RustleTls::LocalDynamic | RustleTls::Descriptor) { 19 } else { 16 };
        let code = bytes.get_mut(start..start + len).ok_or_else(invalid)?;
        if code[..16] != GD {
            return Err(invalid());
        }
        match model {
            RustleTls::Static => return Err(invalid()),
            RustleTls::Descriptor => {
                if code[16..] != [0x90; 3] {
                    return Err(invalid());
                }
                // lea symbol@tlsdesc(%rip), %rax; call *symbol@tlscall(%rax)
                // add %fs:0, %rax; nop
                code.copy_from_slice(&[
                    0x48, 0x8d, 0x05, 0, 0, 0, 0, 0xff, 0x10,
                    0x64, 0x48, 0x03, 0x04, 0x25, 0, 0, 0, 0, 0x90,
                ]);
                tls.offset -= 1;
                tls.flags = RelocationFlags::Elf { r_type: elf::R_X86_64_GOTPC32_TLSDESC };
                call.offset -= 5;
                call.name = tls.name.clone();
                call.addend = 0;
                call.flags = RelocationFlags::Elf { r_type: elf::R_X86_64_TLSDESC_CALL };
                out.extend([tls, call]);
                continue;
            }
            RustleTls::LocalDynamic => {
                let decl = declarations.get_data_decl(DataId::from_name(&tls.name));
                if !decl.tls {
                    return Err(invalid());
                }
                // The module ID in TLSLD is always our own. An imported,
                // weak or interposable symbol can resolve in another DSO.
                if !matches!(decl.linkage, Linkage::Local | Linkage::Hidden) {
                    out.extend([tls, call]);
                    continue;
                }
                if code[16..] != [0x90; 3] {
                    return Err(invalid());
                }
                // lea symbol@tlsld(%rip), %rdi
                // call __tls_get_addr@PLT
                // lea symbol@dtpoff(%rax), %rax
                code.copy_from_slice(&[
                    0x48, 0x8d, 0x3d, 0, 0, 0, 0,
                    0xe8, 0, 0, 0, 0,
                    0x48, 0x8d, 0x80, 0, 0, 0, 0,
                ]);
                tls.offset -= 1;
                tls.flags = RelocationFlags::Elf { r_type: elf::R_X86_64_TLSLD };
                call.offset -= 4;
                let offset = ObjectRelocRecord {
                    offset: call.offset + 7,
                    name: tls.name.clone(),
                    flags: RelocationFlags::Elf { r_type: elf::R_X86_64_DTPOFF32 },
                    addend: 0,
                };
                out.extend([tls, call, offset]);
                continue;
            }
            RustleTls::InitialExec => {
                // addq symbol@gottpoff(%rip), %rax
                code[9..12].copy_from_slice(&[0x48, 0x03, 0x05]);
                tls.flags = RelocationFlags::Elf { r_type: elf::R_X86_64_GOTTPOFF };
            }
            RustleTls::LocalExec => {
                // leaq symbol@tpoff(%rax), %rax
                code[9..12].copy_from_slice(&[0x48, 0x8d, 0x80]);
                tls.flags = RelocationFlags::Elf { r_type: elf::R_X86_64_TPOFF32 };
                tls.addend = 0;
            }
        }
        // movq %fs:0, %rax. Executable models don't need a resolver.
        code[..9].copy_from_slice(&[0x64, 0x48, 0x8b, 0x04, 0x25, 0, 0, 0, 0]);
        tls.offset = call.offset;
        out.push(tls);
    }
    Ok(out)
}

// AArch64 TLSDESC computes a TP-relative offset in x0. Replace its four
// instructions without touching the subsequent MRS and ADD, the temporary
// register, branch offsets, or unwind information.
fn rustle_relax_arm_tls(
    model: RustleTls,
    bytes: &mut [u8],
    first: ObjectRelocRecord,
    input: &mut impl Iterator<Item = ObjectRelocRecord>,
    out: &mut Vec<ObjectRelocRecord>,
) -> Result<(), ModuleError> {
    let invalid = || ModuleError::Backend(anyhow!("unexpected Cranelift AArch64 TLSDESC sequence"));
    let start = first.offset as usize;
    let ModuleRelocTarget::User { namespace: 1, index } = first.name else {
        return Err(invalid());
    };
    if first.addend != 0 || start % 4 != 0 {
        return Err(invalid());
    }
    for (offset, kind) in [
        (4, elf::R_AARCH64_TLSDESC_LD64_LO12),
        (8, elf::R_AARCH64_TLSDESC_ADD_LO12),
        (12, elf::R_AARCH64_TLSDESC_CALL),
    ] {
        let next = input.next().ok_or_else(invalid)?;
        if next.offset as usize != start + offset
            || next.addend != 0
            || !matches!(next.name, ModuleRelocTarget::User { namespace: 1, index: id } if id == index)
            || !matches!(next.flags, RelocationFlags::Elf { r_type } if r_type == kind)
        {
            return Err(invalid());
        }
    }
    let code = bytes.get_mut(start..start + 24).ok_or_else(invalid)?;
    let tmp = u32::from(code[4] & 31);
    let desc = [
        0x90000000, 0xf9400000 | tmp, 0x91000000, 0xd63f0000 | (tmp << 5),
        0xd53bd040 | tmp, 0x8b000000 | (tmp << 16),
    ];
    if tmp == 0 || tmp == 31 || code.chunks_exact(4).zip(desc).any(|(b, op)| b != op.to_le_bytes()) {
        return Err(invalid());
    }
    const NOP: u32 = 0xd503201f;
    let (ops, kinds): ([u32; 4], &[_]) = match model {
        // adrp x0, :gottprel:symbol; ldr x0, [x0, :gottprel_lo12:symbol]
        RustleTls::InitialExec => (
            [0x90000000, 0xf9400000, NOP, NOP],
            &[elf::R_AARCH64_TLSIE_ADR_GOTTPREL_PAGE21, elf::R_AARCH64_TLSIE_LD64_GOTTPREL_LO12_NC],
        ),
        // movz x0, :tprel_g2:symbol; movk x0, :tprel_g1_nc:symbol; movk x0, :tprel_g0_nc:symbol
        RustleTls::LocalExec => (
            [0xd2c00000, 0xf2a00000, 0xf2800000, NOP],
            &[elf::R_AARCH64_TLSLE_MOVW_TPREL_G2, elf::R_AARCH64_TLSLE_MOVW_TPREL_G1_NC,
              elf::R_AARCH64_TLSLE_MOVW_TPREL_G0_NC],
        ),
        RustleTls::Static | RustleTls::LocalDynamic | RustleTls::Descriptor => return Err(invalid()),
    };
    for (word, op) in code.chunks_exact_mut(4).zip(ops) {
        word.copy_from_slice(&op.to_le_bytes());
    }
    for (i, &r_type) in kinds.iter().enumerate() {
        out.push(ObjectRelocRecord {
            offset: first.offset + 4 * i as u32,
            name: first.name.clone(),
            flags: RelocationFlags::Elf { r_type },
            addend: 0,
        });
    }
    Ok(())
}

// R_RISCV_CALL_PLT and R_X86_64_TLSGD share a number. Keep the RV64
// relocation stream separate even in functions without TLS references.
fn rustle_is_riscv_tlsgd(record: &ObjectRelocRecord) -> bool {
    matches!(record.flags, RelocationFlags::Elf { r_type: elf::R_RISCV_TLS_GD_HI20 })
}

fn rustle_relax_riscv_tls(
    model: RustleTls,
    declarations: &ModuleDeclarations,
    func: FuncId,
    bytes: &mut [u8],
    relocs: Vec<ObjectRelocRecord>,
) -> Result<Vec<ObjectRelocRecord>, ModuleError> {
    let invalid = || ModuleError::Backend(anyhow!("unexpected Cranelift RV64 TLSGD sequence"));
    let mut out = Vec::with_capacity(relocs.len());
    let mut input = relocs.into_iter();
    while let Some(mut high) = input.next() {
        if !rustle_is_riscv_tlsgd(&high) {
            out.push(high);
            continue;
        }
        let model = rustle_symbol_tls(model, declarations, &high.name)?;
        let low = input.next().ok_or_else(invalid)?;
        let call = input.next().ok_or_else(invalid)?;
        let start = high.offset as usize;
        if start % 2 != 0 || high.addend != 0 || low.addend != 0 || call.addend != 0
            || !matches!(high.name, ModuleRelocTarget::User { namespace: 1, .. })
            || low.offset as usize != start + 4
            || !matches!(low.name, ModuleRelocTarget::FunctionOffset(id, pos)
                if id == func && pos == high.offset)
            || !matches!(low.flags, RelocationFlags::Elf { r_type: elf::R_RISCV_PCREL_LO12_I })
            || call.offset as usize != start + 8
            || !matches!(call.name, ModuleRelocTarget::LibCall(ir::LibCall::ElfTlsGetAddr))
            || !matches!(call.flags, RelocationFlags::Elf { r_type: elf::R_RISCV_CALL_PLT })
        {
            return Err(invalid());
        }
        // Pinned Cranelift emits four uncompressed words, even with +c.
        // Both replacements produce the address in a0 and retain every
        // following code, unwind and label offset.
        let code = bytes.get_mut(start..start + 16).ok_or_else(invalid)?;
        let gd = [0x00000517_u32, 0x00050513, 0x00000097, 0x000080e7];
        if code.chunks_exact(4).zip(gd).any(|(word, op)| word != op.to_le_bytes()) {
            return Err(invalid());
        }
        let words: [u32; 4] = match model {
            RustleTls::Static => return Err(invalid()),
            RustleTls::Descriptor => {
                // The three trailing relocations all point at the AUIPC
                // label, unlike TPREL which references the TLS object.
                high.flags = RelocationFlags::Elf { r_type: elf::R_RISCV_TLSDESC_HI20 };
                out.push(high);
                for (delta, r_type) in [
                    (0, elf::R_RISCV_TLSDESC_LOAD_LO12),
                    (4, elf::R_RISCV_TLSDESC_ADD_LO12),
                    (8, elf::R_RISCV_TLSDESC_CALL),
                ] {
                    out.push(ObjectRelocRecord {
                        offset: low.offset + delta,
                        name: low.name.clone(),
                        flags: RelocationFlags::Elf { r_type },
                        addend: 0,
                    });
                }
                // auipc a0; ld a1, 0(a0); addi a0, a0, 0; jalr t0, a1
                [0x00000517, 0x00053583, 0x00050513, 0x000582e7]
            }
            RustleTls::InitialExec => {
                // auipc a0, %tls_ie_pcrel_hi(symbol); ld a0, %pcrel_lo(label)(a0)
                // add a0, a0, tp; nop
                high.flags = RelocationFlags::Elf { r_type: elf::R_RISCV_TLS_GOT_HI20 };
                out.extend([high, low]);
                [0x00000517, 0x00053503, 0x00450533, 0x00000013]
            }
            RustleTls::LocalExec => {
                // lui a0, %tprel_hi(symbol); add a0, a0, tp
                // addi a0, a0, %tprel_lo(symbol); nop
                for (delta, r_type) in [
                    (0, elf::R_RISCV_TPREL_HI20),
                    (4, elf::R_RISCV_TPREL_ADD),
                    (8, elf::R_RISCV_TPREL_LO12_I),
                ] {
                    out.push(ObjectRelocRecord {
                        offset: high.offset + delta,
                        name: high.name.clone(),
                        flags: RelocationFlags::Elf { r_type },
                        addend: 0,
                    });
                }
                [0x00000537, 0x00450533, 0x00050513, 0x00000013]
            }
            RustleTls::LocalDynamic => return Err(invalid()),
        };
        for (slot, word) in code.chunks_exact_mut(4).zip(words) {
            slot.copy_from_slice(&word.to_le_bytes());
        }
        if matches!(model, RustleTls::Descriptor) {
            let tail = bytes.get_mut(start + 16..start + 20).ok_or_else(invalid)?;
            if tail != 0x00000013_u32.to_le_bytes() {
                return Err(invalid());
            }
            tail.copy_from_slice(&0x00450533_u32.to_le_bytes()); // add a0, a0, tp
        }
    }
    Ok(out)
}

fn rustle_is_s390_tls(record: &ObjectRelocRecord) -> bool {
    matches!(record.flags, RelocationFlags::Elf { r_type: elf::R_390_TLS_GD64 | elf::R_390_TLS_GDCALL })
}

fn rustle_relax_s390_tls(
    model: RustleTls,
    declarations: &ModuleDeclarations,
    bytes: &mut [u8],
    relocs: Vec<ObjectRelocRecord>,
) -> Result<Vec<ObjectRelocRecord>, ModuleError> {
    use std::collections::BTreeSet;
    let invalid = || ModuleError::Backend(anyhow!("unexpected Cranelift s390x TLSGD sequence"));
    let mut literals = BTreeSet::new();
    let mut symbols = BTreeSet::new();
    let mut calls = BTreeSet::new();
    // The PLT relocation can precede its GDCALL marker in emission order.
    // The literal load can be separated from the call by register allocation.
    for r in relocs.iter().filter(|r| rustle_is_s390_tls(r)) {
        let ModuleRelocTarget::User { namespace: 1, index } = &r.name else {
            return Err(invalid());
        };
        if r.addend != 0 {
            return Err(invalid());
        }
        let at = r.offset as usize;
        if matches!(r.flags, RelocationFlags::Elf { r_type: elf::R_390_TLS_GD64 }) {
            // bras %r1, .+12; .quad symbol@tlsgd
            let start = at.checked_sub(4).ok_or_else(invalid)?;
            if bytes.get(start..at + 8) != Some(&[0xa7, 0x15, 0, 6, 0, 0, 0, 0, 0, 0, 0, 0][..]) {
                return Err(invalid());
            }
            literals.insert(*index);
        } else {
            if bytes.get(at..at + 6) != Some(&[0xc0, 0xe5, 0, 0, 0, 0][..]) || !calls.insert(at + 2) {
                return Err(invalid());
            }
            symbols.insert(*index);
        }
    }
    if literals != symbols {
        return Err(invalid());
    }
    let mut out = Vec::with_capacity(relocs.len());
    for mut r in relocs {
        let at = r.offset as usize;
        if calls.remove(&at) {
            if r.addend != 2
                || !matches!(r.name, ModuleRelocTarget::LibCall(ir::LibCall::ElfTlsGetOffset))
                || !matches!(r.flags, RelocationFlags::Generic {
                    kind: RelocationKind::PltRelative,
                    encoding: RelocationEncoding::S390xDbl,
                    size: 32,
                })
            {
                return Err(invalid());
            }
            continue;
        }
        if !rustle_is_s390_tls(&r) {
            out.push(r);
            continue;
        }
        // The ABI passes the GD index in %r2 and expects a TP-relative
        // offset back in %r2. Preserve the subsequent EAR/AGR sequence.
        let literal = matches!(r.flags, RelocationFlags::Elf { r_type: elf::R_390_TLS_GD64 });
        match (rustle_symbol_tls(model, declarations, &r.name)?, literal) {
            (RustleTls::LocalExec, true) => {
                r.flags = RelocationFlags::Elf { r_type: elf::R_390_TLS_LE64 };
                out.push(r);
            }
            (RustleTls::LocalExec, false) => {
                // brcl 0, . (six-byte nop). The literal already supplies %r2.
                bytes[at..at + 6].copy_from_slice(&[0xc0, 0x04, 0, 0, 0, 0]);
            }
            (RustleTls::InitialExec, true) => {}
            (RustleTls::InitialExec, false) => {
                // lgrl %r2, symbol@indntpoff. The unused literal stays zero.
                bytes[at..at + 6].copy_from_slice(&[0xc4, 0x28, 0, 0, 0, 0]);
                r.offset += 2;
                r.addend = 2;
                r.flags = RelocationFlags::Elf { r_type: elf::R_390_TLS_IEENT };
                out.push(r);
            }
            _ => return Err(invalid()),
        }
    }
    if !calls.is_empty() {
        return Err(invalid());
    }
    Ok(out)
}
