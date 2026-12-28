// GNU as emits a separate ELF file. A Rust local copy cannot be exported
// under its original name because other CGUs may define the very same copy.
// Give only the assembler's unresolved local references a hidden CGU alias.
fn rustle_asm_aliases(
    output: &mut object::write::Object<'_>,
    assembly: &std::path::Path,
    cgu: &str,
) -> Result<(), String> {
    use object::{Object as _, ObjectSymbol as _, SymbolKind, SymbolScope};
    let bytes = std::fs::read(assembly).map_err(|err| format!("reading assembly object: {err}"))?;
    let file =
        object::File::parse(&*bytes).map_err(|err| format!("reading assembly ELF: {err}"))?;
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
        let alias = format!("__rustle_asm_{}_{cgu}_{}", cgu.len(), renames.len());
        if output.symbol_id(alias.as_bytes()).is_some() || name.contains('=') {
            return Err(format!("cannot alias assembly operand {name}"));
        }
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
    // Bound argv even for crates with many assembly operands.
    for batch in renames.chunks(64) {
        let status = std::process::Command::new("objcopy")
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
