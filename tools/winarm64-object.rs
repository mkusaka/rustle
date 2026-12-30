// Windows ARM64 .pdata entries contain two 32-bit image-relative RVAs.
// Keep .xdata aligned so the low bits select the unpacked representation.
fn rustle_emit_winarm64(product: &mut ObjectProduct, mut tables: Vec<(FuncId, Vec<u8>)>) {
    use cranelift_object::object::{
        BinaryFormat, RelocationEncoding, RelocationFlags, RelocationKind, SectionKind, write,
    };
    if tables.is_empty() || product.object.format() != BinaryFormat::Coff {
        return;
    }
    tables.sort_by_key(|(id, _)| {
        let symbol = product.object.symbol(product.function_symbol(*id));
        (symbol.section.id().unwrap(), symbol.value)
    });
    let pdata = product.object.add_section(Vec::new(), b".pdata".to_vec(), SectionKind::ReadOnlyData);
    let xdata = product.object.add_section(Vec::new(), b".xdata".to_vec(), SectionKind::ReadOnlyData);
    let xbase = product.object.section_symbol(xdata);
    for (id, bytes) in tables {
        let start = product.function_symbol(id);
        let data = product.object.append_section_data(xdata, &bytes, 4);
        let pair = product.object.append_section_data(pdata, &[0; 8], 4);
        for (offset, symbol, addend) in [(pair, start, 0), (pair + 4, xbase, data as i64)] {
            product.object.add_relocation(pdata, write::Relocation {
                offset, symbol, addend,
                flags: RelocationFlags::Generic {
                    kind: RelocationKind::ImageOffset, encoding: RelocationEncoding::Generic, size: 32,
                },
            }).unwrap();
        }
    }
}
