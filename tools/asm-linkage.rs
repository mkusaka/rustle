// GNU as emits a separate ELF file. A Rust local copy cannot be exported
// under its original name because other CGUs may define the very same copy.
// Give only the assembler's unresolved local references a hidden CGU alias.
fn rustle_asm_aliases(
    output: &mut object::write::Object<'_>,
    assembly: &std::path::Path,
    objcopy: &std::path::Path,
    cgu: &str,
) -> Result<(), String> {
    use object::{Object as _, ObjectSection as _, ObjectSymbol as _, SymbolKind, SymbolScope};
    let bytes = std::fs::read(assembly).map_err(|err| format!("reading assembly object: {err}"))?;
    let file =
        object::File::parse(&*bytes).map_err(|err| format!("reading assembly ELF: {err}"))?;
    let asm_names: std::collections::BTreeSet<_> = file
        .symbols()
        .filter_map(|symbol| symbol.name().ok())
        .collect();
    let mut next_alias = 0usize;
    let mut fresh = |output: &object::write::Object<'_>| loop {
        let candidate = format!("__rustle_asm_{}_{cgu}_{next_alias}", cgu.len());
        next_alias += 1;
        if output.symbol_id(candidate.as_bytes()).is_none()
            && !asm_names.contains(candidate.as_str())
        {
            break candidate;
        }
    };
    let mut renames = Vec::new();
    for reference in file.symbols().filter(|sym| sym.is_undefined()) {
        let Ok(name) = reference.name() else { continue };
        let Some(id) = output.symbol_id(name.as_bytes()) else {
            continue;
        };
        let symbol = output.symbol(id);
        if symbol.scope != SymbolScope::Compilation
            || symbol.section.id().is_none()
            || !matches!(
                symbol.kind,
                SymbolKind::Text | SymbolKind::Data | SymbolKind::Tls
            )
        {
            continue;
        }
        // export_name symbols (including names with '=') are external and
        // skipped above. Never split a local name at objcopy's delimiter.
        if name.contains('=') {
            return Err(format!(
                "cannot pass local symbol {name:?} to objcopy --redefine-sym"
            ));
        }
        let alias = fresh(output);
        output.add_symbol(object::write::Symbol {
            name: alias.as_bytes().to_vec(),
            value: symbol.value,
            size: symbol.size,
            kind: symbol.kind,
            scope: SymbolScope::Linkage,
            weak: false,
            section: symbol.section,
            flags: object::SymbolFlags::None,
        });
        renames.push(format!("--redefine-sym={name}={alias}"));
    }
    // A .local definition in global_asm! may also satisfy an extern
    // declaration in the same CGU. Keep the original local name and add
    // an alias at its exact section offset. The Rust relocation retains its
    // SymbolId, and the hidden reference keeps the alias out of .dynsym.
    for definition in file.symbols().filter(|sym| sym.is_local()) {
        let Ok(name) = definition.name() else {
            continue;
        };
        let Some(id) = output.symbol_id(name.as_bytes()) else {
            continue;
        };
        let import = output.symbol(id);
        if !import.is_undefined()
            || import.weak
            || !matches!(import.kind, SymbolKind::Text | SymbolKind::Data)
        {
            continue;
        }
        let kind = match definition.kind() {
            SymbolKind::Text => ",function",
            SymbolKind::Data => ",object",
            SymbolKind::Unknown => "",
            _ => continue,
        };
        let Some(index) = definition.section_index() else {
            continue;
        };
        let section = file
            .section_by_index(index)
            .map_err(|err| err.to_string())?;
        let section_name = section.name().map_err(|err| err.to_string())?;
        // objcopy accepts a section name, not a section index. Never guess
        // when the assembler emitted multiple sections with the same name.
        if section_name.is_empty()
            || section_name.contains([':', ',', '='])
            || file
                .sections()
                .any(|s| s.index() != index && s.name().ok() == Some(section_name))
        {
            return Err(format!("ambiguous assembly section for {name:?}"));
        }
        let offset = definition
            .address()
            .checked_sub(section.address())
            .ok_or_else(|| format!("invalid assembly symbol offset for {name:?}"))?;
        let alias = fresh(output);
        renames.push(format!(
            "--add-symbol={alias}={section_name}:0x{offset:x},global{kind}"
        ));
        let import = output.symbol_mut(id);
        import.name = alias.into_bytes();
        import.scope = SymbolScope::Linkage;
        import.flags = object::SymbolFlags::None;
    }
    // Bound argv even for crates with many assembly operands.
    for batch in renames.chunks(64) {
        let status = std::process::Command::new(objcopy)
            .args(batch)
            .arg(assembly)
            .status()
            .map_err(|err| format!("running objcopy for assembly operands: {err}"))?;
        if !status.success() {
            return Err(format!("objcopy for assembly operands failed: {status}"));
        }
    }
    Ok(())
}
