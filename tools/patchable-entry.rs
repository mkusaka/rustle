#[derive(Default)]
pub(crate) struct EntryPad {
    ibt: bool,
    prefix: u8,
    entry: u8,
    section: String,
    body: u32,
    fentry: bool,
}

impl EntryPad {
    pub(crate) fn new(
        options: &rustc_session::config::PatchableFunctionEntry,
        attr: Option<rustc_middle::middle::codegen_fn_attrs::PatchableFunctionEntry>,
        fentry: bool,
        ibt: bool,
    ) -> Option<Self> {
        let mut prefix = options.prefix();
        let mut entry = options.entry();
        if prefix == 0 && entry == 0 && attr.is_none() && !fentry && !ibt {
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
        (prefix != 0 || entry != 0 || fentry || ibt).then_some(Self {
            ibt,
            prefix,
            entry,
            section,
            body: 0,
            fentry,
        })
    }

    pub(crate) fn assembly(self, body: &str) -> (String, String) {
        let call = if self.fentry { "call __fentry__\n" } else { "" };
        let endbr = if self.ibt { "endbr64\n" } else { "" };
        if self.prefix == 0 && self.entry == 0 {
            return (String::new(), format!("{endbr}{call}"));
        }
        let record = format!(
            ".L{body}_patch:\n.pushsection {:?},\"awo\",@progbits,.L{body}_patch\n\
             .balign 8\n.quad .L{body}_patch\n.popsection\n",
            self.section,
        );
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

    fn entry_size(&self) -> u32 {
        u32::from(self.entry) + self.call_size() + if self.ibt { 4 } else { 0 }
    }

    fn define(
        &mut self,
        module: &mut impl Module,
        id: FuncId,
        ctx: &mut Context,
        ctrl_plane: &mut ControlPlane,
        landings: &mut std::collections::BTreeMap<u32, u32>,
    ) -> ModuleResult<()> {
        ctx.compile(module.isa(), ctrl_plane)?;
        let code = &ctx.compiled_code().unwrap().buffer;
        // Preserve the alignment CLIF assumed for embedded constants. Any
        // alignment padding precedes the first recorded patch point.
        let total = u32::from(self.prefix) + self.entry_size();
        self.body = total.next_multiple_of(code.min_alignment);
        let mut bytes = vec![0x90; self.body as usize];
        const ENDBR64: [u8; 4] = [0xf3, 0x0f, 0x1e, 0xfa];
        if self.ibt {
            let entry = (self.body - self.entry_size()) as usize;
            bytes[entry..entry + 4].copy_from_slice(&ENDBR64);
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
        module.define_function_bytes(id, u64::from(code.min_alignment), &bytes, &relocs)
    }

    fn call_size(&self) -> u32 {
        if self.fentry { 5 } else { 0 }
    }

    pub(crate) fn publish(self, product: &mut ObjectProduct, id: FuncId) {
        use cranelift_object::object::{RelocationFlags, SectionFlags, SectionKind, elf, write};

        // DWARF and FDE relocations were resolved against the original CLIF
        // body. Calls and function pointers resolve against the entry symbol.
        let symbol = product.function_symbol(id);
        let f = product.object.symbol_mut(symbol);
        let entry_size = u64::from(self.entry_size());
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
        if let SectionFlags::Elf { sh_flags, .. } = product.object.section_flags_mut(section) {
            *sh_flags |= elf::SHF_LINK_ORDER;
        }
        product.object.set_section_data(section, vec![0; 8], 8);
        product
            .object
            .add_relocation(
                section,
                write::Relocation {
                    offset: 0,
                    symbol: text,
                    addend: i64::try_from(start).unwrap() - i64::from(self.prefix),
                    flags: RelocationFlags::Elf {
                        r_type: elf::R_X86_64_64,
                    },
                },
            )
            .unwrap();
    }
}
