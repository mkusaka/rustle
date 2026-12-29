//! The Quick adapter supplies complete, relocation-free x86-64 functions.
//! Keep each function independently discardable by the ELF linker.
#[path = "quick_cfi.rs"]
pub(super) mod cfi;
#[path = "quick_dwarf.rs"]
mod dwarf;
use object::write::{Object, SectionId, Symbol, SymbolSection};
use object::{
    Architecture, BinaryFormat, Endianness, SectionKind, SymbolFlags, SymbolKind, SymbolScope,
};
use std::io;

pub(super) struct QuickObject(Object<'static>, Option<dwarf::Sections>, Option<SectionId>);

impl QuickObject {
    pub(super) fn new() -> Self {
        Self(
            Object::new(BinaryFormat::Elf, Architecture::X86_64, Endianness::Little),
            None,
            None,
        )
    }

    pub(super) fn add(
        &mut self,
        name: String,
        hidden: bool,
        code: Vec<u8>,
    ) -> io::Result<SectionId> {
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
        Ok(section)
    }

    pub(super) fn unwind(&mut self, section: SectionId, rows: Vec<u8>) -> io::Result<()> {
        cfi::append(&mut self.0, &mut self.2, section, rows)
    }

    pub(super) fn source(
        &mut self,
        section: SectionId,
        dir: &[u8],
        file: &[u8],
        line: usize,
    ) -> io::Result<()> {
        self.1
            .get_or_insert_with(|| dwarf::Sections::new(&mut self.0))
            .add(&mut self.0, section, dir, file, line)
    }

    pub(super) fn finish(mut self) -> io::Result<Vec<u8>> {
        self.0
            .add_section(Vec::new(), b".note.GNU-stack".to_vec(), SectionKind::Other);
        self.0.write().map_err(io::Error::other)
    }
}
