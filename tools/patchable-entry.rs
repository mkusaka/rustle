pub(crate) struct EntryPad {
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
    ) -> Option<Self> {
        let mut prefix = options.prefix();
        let mut entry = options.entry();
        if prefix == 0 && entry == 0 && attr.is_none() && !fentry {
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
        (prefix != 0 || entry != 0 || fentry).then_some(Self {
            prefix,
            entry,
            section,
            body: 0,
            fentry,
        })
    }

    pub(crate) fn assembly(self, body: &str) -> (String, String) {
        let call = if self.fentry { "call __fentry__\n" } else { "" };
        if self.prefix == 0 && self.entry == 0 {
            return (String::new(), call.to_owned());
        }
        let prefix = format!(
            ".L{body}_patch:\n.pushsection {:?},\"awo\",@progbits,.L{body}_patch\n\
             .balign 8\n.quad .L{body}_patch\n.popsection\n.fill {},1,0x90\n",
            self.section, self.prefix,
        );
        (prefix, format!(".fill {},1,0x90\n{call}", self.entry))
    }

    fn define(
        &mut self,
        module: &mut impl Module,
        id: FuncId,
        ctx: &mut Context,
        ctrl_plane: &mut ControlPlane,
    ) -> ModuleResult<()> {
        ctx.compile(module.isa(), ctrl_plane)?;
        let code = &ctx.compiled_code().unwrap().buffer;
        // Preserve the alignment CLIF assumed for embedded constants. Any
        // alignment padding precedes the first recorded patch point.
        let total = u32::from(self.prefix) + u32::from(self.entry) + self.call_size();
        self.body = total.next_multiple_of(code.min_alignment);
        let mut bytes = vec![0x90; self.body as usize];
        if self.fentry {
            // Direct call before the first prologue instruction. x86 fentry
            // hooks preserve all incoming argument registers.
            let end = bytes.len();
            bytes[end - 5..].copy_from_slice(&[0xe8, 0, 0, 0, 0]);
        }
        bytes.extend_from_slice(code.data());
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
        let entry_size = u64::from(self.entry) + u64::from(self.call_size());
        f.value -= entry_size;
        f.size += entry_size;
        if self.fentry {
            use cranelift_object::object::{SymbolFlags, SymbolKind, SymbolScope};
            let offset = f.value + u64::from(self.entry) + 1;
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
