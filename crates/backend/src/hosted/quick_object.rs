//! The Quick adapter supplies complete, relocation-free x86-64 functions.
//! Keep each function independently discardable by the ELF linker.
use object::write::{Object, Symbol, SymbolSection};
use object::{
    Architecture, BinaryFormat, Endianness, SectionKind, SymbolFlags, SymbolKind, SymbolScope,
};
use std::io;

pub(super) struct QuickObject(Object<'static>);

impl QuickObject {
    pub(super) fn new() -> Self {
        Self(Object::new(
            BinaryFormat::Elf,
            Architecture::X86_64,
            Endianness::Little,
        ))
    }

    pub(super) fn add(&mut self, name: String, hidden: bool, code: Vec<u8>) -> io::Result<()> {
        if code.is_empty()
            || !name.starts_with("_R")
            || !name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
            || self.0.symbol_id(name.as_bytes()).is_some()
        {
            return Err(io::Error::other("invalid or duplicate Quick function"));
        }
        let section = self.0.add_section(
            Vec::new(),
            format!(".text.rustle.{name}").into_bytes(),
            SectionKind::Text,
        );
        let size = code.len() as u64;
        self.0.section_mut(section).set_data(code, 16);
        self.0.add_symbol(Symbol {
            name: name.into_bytes(),
            value: 0,
            size,
            kind: SymbolKind::Text,
            scope: if hidden {
                SymbolScope::Linkage
            } else {
                SymbolScope::Dynamic
            },
            weak: false,
            section: SymbolSection::Section(section),
            flags: SymbolFlags::None,
        });
        Ok(())
    }

    pub(super) fn finish(mut self) -> io::Result<Vec<u8>> {
        self.0
            .add_section(Vec::new(), b".note.GNU-stack".to_vec(), SectionKind::Other);
        self.0.write().map_err(io::Error::other)
    }
}
