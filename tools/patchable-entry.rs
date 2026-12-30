#[derive(Default)]
pub(crate) struct EntryPad {
    pub(crate) alignment: u32,
    pub(crate) arm64: bool,
    // Byte width of a RISC-V NOP, or zero on other targets.
    pub(crate) rv64_width: u32,
    arm_bti: bool,
    ibt: bool,
    prefix: u8,
    entry: u8,
    section: String,
    body: u32,
    xray: bool,
    pub(crate) xray_exit: bool,
    exits: Vec<(u32, u8)>,
    pub(crate) filter: Option<(usize, bool)>,
    wide: Option<Box<(String, String)>>,
    fentry: bool,
}

impl EntryPad {
    pub(crate) fn new(
        options: &rustc_session::config::PatchableFunctionEntry,
        attr: Option<rustc_middle::middle::codegen_fn_attrs::PatchableFunctionEntry>,
        xray: bool,
        xray_exit: bool,
        filter: Option<(usize, bool)>,
        fentry: bool,
        ibt: bool,
    ) -> Option<Self> {
        let mut prefix = options.prefix();
        let mut entry = options.entry();
        if prefix == 0 && entry == 0 && attr.is_none() && !xray && !xray_exit && !fentry && !ibt {
            return None;
        }
        let mut section = options
            .section()
            .unwrap_or("__patchable_function_entries")
            .to_owned();
        if let Some(attr) = attr {
            if let Some(name) = attr.section() {
                section = name.as_str().to_owned();
            }
            if attr.prefix().is_some() || attr.entry().is_some() {
                prefix = attr.prefix().unwrap_or(0);
                entry = attr.entry().unwrap_or(0);
            }
        }
        (prefix != 0 || entry != 0 || xray || xray_exit || fentry || ibt).then_some(Self {
            alignment: 0,
            arm64: false,
            rv64_width: 0,
            arm_bti: false,
            ibt,
            prefix,
            entry,
            section,
            body: 0,
            xray,
            xray_exit,
            exits: Vec::new(),
            filter,
            wide: None,
            fentry,
        })
    }

    // Wide functions have a public assembly adapter and a private CLIF
    // body. Use the body's decision, but never instrument both addresses.
    pub(crate) fn deferred(filter: (usize, bool), traced: String, plain: String) -> Self {
        Self {
            filter: Some(filter),
            wide: Some(Box::new((traced, plain))),
            ..Self::default()
        }
    }

    pub(crate) fn untraced(&self) -> Self {
        Self {
            alignment: self.alignment,
            ibt: self.ibt,
            section: self.section.clone(),
            prefix: self.prefix,
            entry: self.entry,
            fentry: self.fentry,
            ..Self::default()
        }
    }

    pub(crate) fn take_wrapper(&mut self) -> Option<String> {
        self.wide.take().map(|options| {
            let (traced, plain) = *options;
            if self.filter.is_some() { traced } else { plain }
        })
    }

    pub(crate) fn assembly(self, body: &str) -> (String, String) {
        let alignment = self.alignment;
        let reserved = if self.xray || self.xray_exit {
            u32::from(self.prefix).next_multiple_of(2)
        } else {
            u32::from(self.prefix)
        };
        let (mut prefix, entry) = self.assembly_entry(body);
        if alignment > 1 {
            let gap = reserved.next_multiple_of(alignment) - reserved;
            prefix = format!(".balign {alignment}\n.fill {gap},1,0x90\n{prefix}");
        }
        (prefix, entry)
    }

    fn assembly_entry(self, body: &str) -> (String, String) {
        let patch = if self.prefix == 0 && self.entry == 0 {
            String::new()
        } else {
            format!(
                ".L{body}_patch:\n.pushsection {:?},\"awo\",@progbits,.L{body}_patch\n\
                 .balign 8\n.quad .L{body}_patch\n.popsection\n",
                self.section,
            )
        };
        let call = if self.fentry { "call __fentry__\n" } else { "" };
        if self.xray || self.xray_exit {
            // Wide SysV functions expose an assembly adapter. The map
            // belongs to this public entry alone, never the private body.
            let landing = if self.ibt { "endbr64\n" } else { "" };
            let (sled, record) = if self.xray {
                (".byte 0xeb,0x09\n.fill 10,1,0x90\n", format!(
                    ".quad .L{body}_sled - .\n.quad .L{body}_xray - .\n\
                     .byte 0,1,2\n.zero 13\n"
                ))
            } else {
                ("", String::new())
            };
            let exit = if self.xray_exit {
                format!(
                    ".quad .L{body}_xray_exit - .\n.quad .L{body}_xray - .\n\
                     .byte 1,1,2\n.zero 13\n"
                )
            } else {
                String::new()
            };
            let mut prefix = ".p2align 1\n".to_owned();
            let mut point = patch;
            if self.prefix != 0 {
                // Keep the public symbol even. Extra padding precedes
                // the patch point and is not part of the requested pad.
                if self.prefix % 2 != 0 {
                    prefix.push_str(".byte 0x90\n");
                }
                prefix.push_str(&point);
                prefix.push_str(&format!(".fill {},1,0x90\n", self.prefix));
                point.clear();
            }
            let nops = self.sled_gap();
            let entry = format!(
                ".L{body}_xray:\n{landing}{point}.fill {nops},1,0x90\n.L{body}_sled:\n{sled}{call}\
                 .pushsection xray_instr_map,\"ao\",@progbits,.L{body}_xray\n\
                 .balign 8\n{record}{exit}.popsection\n"
            );
            return (prefix, entry);
        }
        let endbr = if self.ibt { "endbr64\n" } else { "" };
        if self.prefix == 0 && self.entry == 0 {
            return (String::new(), format!("{endbr}{call}"));
        }
        let record = patch;
        let entry = format!(".fill {},1,0x90\n{call}", self.entry);
        if self.prefix == 0 {
            (String::new(), format!("{endbr}{record}{entry}"))
        } else {
            (
                format!("{record}.fill {},1,0x90\n", self.prefix),
                format!("{endbr}{entry}"),
            )
        }
    }

    // rustc counts instructions, while ELF, CFI and CLIF offsets are bytes.
    fn prefix_bytes(&self) -> u32 {
        u32::from(self.prefix) * if self.arm64 { 4 } else { self.rv64_width.max(1) }
    }

    fn public_offset(&self) -> u32 {
        self.prefix_bytes().next_multiple_of(self.alignment.max(2))
    }

    fn sled_gap(&self) -> u32 {
        if self.arm64 {
            return u32::from(self.entry) * 4;
        }
        u32::from(self.entry).next_multiple_of(2)
    }

    fn public_entry_size(&self) -> u32 {
        if self.xray || self.xray_exit || self.alignment > 1 {
            self.body - self.public_offset()
        } else {
            self.entry_size()
        }
    }

    fn entry_size(&self) -> u32 {
        if self.rv64_width != 0 {
            return u32::from(self.entry) * self.rv64_width;
        }
        if self.arm64 {
            return self.sled_gap() + if self.xray { 32 } else if self.arm_bti { 4 } else { 0 };
        }
        // A pre-prologue hook needs five bytes in addition to the sled.
        // Round the NOP count independently so odd pads cannot overlap it.
        let nops = if self.xray || self.xray_exit { self.sled_gap() } else { u32::from(self.entry) };
        let sled = if self.xray { 12 } else { 0 };
        let call = if self.fentry { 5 } else { 0 };
        nops + sled + call + if self.ibt { 4 } else { 0 }
    }

    fn define(
        &mut self,
        module: &mut impl Module,
        id: FuncId,
        ctx: &mut Context,
        ctrl_plane: &mut ControlPlane,
        landings: &mut std::collections::BTreeMap<u32, u32>,
    ) -> ModuleResult<()> {
        ctx.func.rustle_xray_filter = self.filter;
        ctx.func.rustle_xray_exit = self.xray_exit;
        ctx.compile(module.isa(), ctrl_plane)?;
        let code = &ctx.compiled_code().unwrap().buffer;
        if !code.rustle_xray_selected {
            self.filter = None;
            self.xray = false;
            self.xray_exit = false;
        }
        self.exits.extend_from_slice(&code.rustle_xray);
        // Preserve the alignment CLIF assumed for embedded constants. Any
        // alignment padding precedes the first recorded patch point.
        // Even an exit-only leaf can begin directly at its RET sled.
        // Request the necessary alignment without inserting an entry pad.
        // A prefix precedes the public symbol, but entry NOPs would hide
        // CLIF's landing instruction from an indirect caller. Keep the
        // compiled prologue and its unwind offsets intact after the NOPs.
        self.arm_bti = self.arm64 && self.entry != 0 && module.isa().isa_flags().iter()
            .any(|flag| flag.name == "use_bti" && flag.as_bool() == Some(true));
        let traced = self.xray || self.xray_exit;
        let exit_only = self.xray_exit && !self.xray && !self.ibt && !self.fentry && self.entry == 0 && self.prefix == 0;
        let aligned = self.alignment > 1;
        let public = if traced || aligned { self.public_offset() } else { 0 };
        let total = if traced {
            (public + self.entry_size()).max(2).next_multiple_of(2)
        } else if aligned {
            public + self.entry_size()
        } else {
            self.prefix_bytes() + self.entry_size()
        };
        let rounded = total.next_multiple_of(code.min_alignment);
        self.body = if exit_only { 0 } else { rounded };
        let mut bytes = vec![0x90; self.body as usize];
        const ENDBR64: [u8; 4] = [0xf3, 0x0f, 0x1e, 0xfa];
        if self.ibt {
            let entry = if traced || aligned { public as usize } else { (self.body - self.entry_size()) as usize };
            bytes[entry..entry + 4].copy_from_slice(&ENDBR64);
        }
        if self.rv64_width != 0 {
            // c.nop or addi x0, x0, 0. Keep the original CLIF body
            // alignment, including any padding before the first patch.
            let nop: &[u8] = if self.rv64_width == 2 { &[1, 0] } else { &[0x13, 0, 0, 0] };
            for word in bytes.chunks_exact_mut(nop.len()) {
                word.copy_from_slice(nop);
            }
        } else if self.arm64 {
            // AArch64 XRay sleds are eight instructions. The unpatched
            // entry jumps over seven NOPs to the original prologue.
            for word in bytes.chunks_exact_mut(4) {
                word.copy_from_slice(&0xd503201fu32.to_le_bytes());
            }
            if self.arm_bti {
                let entry = if aligned { public } else { self.body - self.entry_size() } as usize;
                bytes[entry..entry + 4].copy_from_slice(&0xd503245fu32.to_le_bytes());
            }
            if self.xray {
                let sled = (public + self.sled_gap()) as usize;
                bytes[sled..sled + 4].copy_from_slice(&0x14000008u32.to_le_bytes());
            }
        } else if self.xray {
            // Put alignment padding *after* the eleven-byte sled. If a
            // constant pool needs 16-byte alignment, beginning the sled
            // twelve bytes before the body would misalign the public symbol.
            let sled = (public + self.sled_gap()) as usize + if self.ibt { ENDBR64.len() } else { 0 };
            bytes[sled..sled + 2].copy_from_slice(&[0xeb, 9]);
        }
        if self.fentry {
            // Direct call before the first prologue instruction. x86 fentry
            // hooks preserve all incoming argument registers.
            let end = bytes.len();
            bytes[end - 5..].copy_from_slice(&[0xe8, 0, 0, 0, 0]);
        }
        bytes.extend_from_slice(code.data());
        if self.ibt {
            // The unwinder can jump to a cleanup block inside this function.
            // Keep internal branches and CLIF offsets intact. Each unique
            // landing pad gets an ENDBR64 + rel32 jump after the original body.
            for site in code.call_sites() {
                for handler in site.exception_handlers {
                    if let cranelift_codegen::MachExceptionHandler::Tag(_, dest) = handler {
                        let target = dest.as_offset();
                        if landings.contains_key(&target) {
                            continue;
                        }
                        let too_large = |_| cranelift_codegen::CodegenError::ImplLimitExceeded;
                        let offset = u32::try_from(bytes.len()).map_err(too_large)? - self.body;
                        let rel = i64::from(target) - (i64::from(offset) + 9);
                        let jump = i32::try_from(rel).map_err(too_large)?;
                        bytes.extend_from_slice(&ENDBR64);
                        bytes.push(0xe9);
                        bytes.extend_from_slice(&jump.to_le_bytes());
                        landings.insert(target, offset);
                    }
                }
            }
        }
        let mut relocs = Vec::new();
        for r in code.relocs() {
            let mut reloc = ModuleReloc::from_mach_reloc(r, &ctx.func, id);
            reloc.offset += self.body;
            if let cranelift_module::ModuleRelocTarget::FunctionOffset(_, offset) = &mut reloc.name
            {
                *offset += self.body;
            }
            relocs.push(reloc);
        }
        if self.xray || self.xray_exit {
            let alignment = u64::from(rounded).next_power_of_two();
            return module.define_function_bytes(id, alignment.max(u64::from(self.alignment)), &bytes, &relocs);
        }
        module.define_function_bytes(id, u64::from(code.min_alignment.max(self.alignment)), &bytes, &relocs)
    }

    pub(crate) fn publish(self, product: &mut ObjectProduct, id: FuncId) {
        use cranelift_object::object::{RelocationFlags, SectionFlags, SectionKind, elf, write};

        // XRay maps and patch tables both follow their function section
        // through linker GC. Keep the flag conversion shared across object versions.
        let link_order = |flags: &mut SectionFlags| {
            if let SectionFlags::Elf { sh_flags, .. } = flags {
                *sh_flags |= elf::SHF_LINK_ORDER;
            }
        };

        // DWARF and FDE relocations were resolved against the original CLIF
        // body. Calls and function pointers resolve against the entry symbol.
        let symbol = product.function_symbol(id);
        let f = product.object.symbol_mut(symbol);
        let entry_size = u64::from(self.public_entry_size());
        let prefix = self.prefix_bytes();
        f.value -= entry_size;
        f.size += entry_size;
        if self.fentry {
            use cranelift_object::object::{SymbolFlags, SymbolKind, SymbolScope};
            let offset = f.value + entry_size - 4;
            let section = f.section.id().unwrap();
            let obj = &mut product.object;
            let hook = obj.symbol_id(b"__fentry__").unwrap_or_else(|| {
                obj.add_symbol(write::Symbol {
                    name: b"__fentry__".to_vec(),
                    value: 0,
                    size: 0,
                    kind: SymbolKind::Text,
                    scope: SymbolScope::Unknown,
                    weak: false,
                    section: write::SymbolSection::Undefined,
                    flags: SymbolFlags::None,
                })
            });
            obj.add_relocation(
                section,
                write::Relocation {
                    offset,
                    symbol: hook,
                    addend: -4,
                    flags: RelocationFlags::Elf {
                        r_type: elf::R_X86_64_PLT32,
                    },
                },
            )
            .unwrap();
        }
        if self.xray || !self.exits.is_empty() {
            let obj = &mut product.object;
            let (text, start) = obj.symbol_section_and_offset(symbol).unwrap();
            let map = obj.add_section(Vec::new(), b"xray_instr_map".to_vec(), SectionKind::ReadOnlyData);
            link_order(obj.section_flags_mut(map));
            // Every location is relative to its own field. Exit offsets
            // refer to the CLIF body, after any public entry sled.
            let mut records = Vec::new();
            let mut targets = Vec::new();
            if self.xray {
                // Keep the public ENDBR64 intact when the sled is activated.
                let sled = start + u64::from(self.sled_gap()) + if self.ibt { 4 } else { 0 };
                targets.extend([sled, start]);
                records.extend_from_slice(&[0; 32]);
                records[16..19].copy_from_slice(&[0, 1, 2]);
            }
            for (offset, kind) in self.exits {
                targets.extend([start + entry_size + u64::from(offset), start]);
                let mut record = [0; 32];
                record[16..19].copy_from_slice(&[kind, 1, 2]);
                records.extend_from_slice(&record);
            }
            obj.set_section_data(map, records, 8);
            for (index, target) in targets.into_iter().enumerate() {
                obj.add_relocation(map, write::Relocation {
                    offset: (index / 2 * 32 + index % 2 * 8) as u64,
                    symbol: text,
                    addend: i64::try_from(target).unwrap(),
                    flags: RelocationFlags::Elf {
                        r_type: if self.arm64 { elf::R_AARCH64_PREL64 } else { elf::R_X86_64_PC64 },
                    },
                }).unwrap();
            }
        }
        if self.prefix == 0 && self.entry == 0 {
            return;
        }
        let (text, start) = product.object.symbol_section_and_offset(symbol).unwrap();
        // Without prefix NOPs, the first patch point follows ENDBR64.
        let start = start + if self.ibt && self.prefix == 0 { 4 } else { 0 };
        let section =
            product
                .object
                .add_section(Vec::new(), self.section.into_bytes(), SectionKind::Data);
        link_order(product.object.section_flags_mut(section));
        product.object.set_section_data(section, vec![0; 8], 8);
        product
            .object
            .add_relocation(
                section,
                write::Relocation {
                    offset: 0,
                    symbol: text,
                    // Without prefix NOPs the first patch point follows
                    // BTI. With a prefix the table points before the entry.
                    addend: i64::try_from(start).unwrap() - i64::from(prefix)
                        + if self.arm_bti && prefix == 0 { 4 } else { 0 },
                    flags: RelocationFlags::Elf {
                        r_type: if self.arm64 {
                            elf::R_AARCH64_ABS64
                        } else if self.rv64_width != 0 {
                            elf::R_RISCV_64
                        } else {
                            elf::R_X86_64_64
                        },
                    },
                },
            )
            .unwrap();
    }
}
