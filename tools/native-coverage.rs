// A record holds a naturally aligned hit count, record size, followed by
// the source locations associated with a single virtual coverage block.
// Keep relocations out of the table so a PIE can dump it directly.
fn native_counter<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    scope: mir::SourceScope,
    kind: &mir::coverage::CoverageKind,
) {
    use cranelift_codegen::ir::AtomicRmwOp;
    use rustc_middle::mir::coverage::{CoverageKind, MappingKind};

    if !fx.tcx.sess.instrument_coverage() {
        return;
    }
    let CoverageKind::VirtualCounter { bcb } = *kind else {
        return;
    };
    let instance = scope
        .inlined_instance(&fx.mir.source_scopes)
        .map(|i| fx.monomorphize(i))
        .unwrap_or(fx.instance);
    let Some(info) = fx
        .tcx
        .instance_mir(instance.def)
        .coverage_mir_info
        .as_deref()
    else {
        return;
    };
    let mut record = vec![0u8; 16];
    for mapping in &info.mappings {
        let MappingKind::Code { bcb: id } = mapping.kind else {
            continue;
        };
        if id == bcb {
            native_region(fx.tcx, &mut record, mapping.span);
        }
    }
    if record.len() == 16 {
        return;
    }
    let id = native_record(fx.module, record);
    let global = fx.module.declare_data_in_func(id, fx.bcx.func);
    let ptr = fx.bcx.ins().symbol_value(fx.pointer_type, global);
    let one = fx.bcx.ins().iconst(types::I64, 1);
    fx.bcx.ins().atomic_rmw(
        types::I64,
        MemFlagsData::trusted(),
        AtomicRmwOp::Add,
        ptr,
        one,
    );
}

fn native_record(module: &mut dyn Module, mut record: Vec<u8>) -> cranelift_module::DataId {
    let len = record.len() as u64;
    record[8..16].copy_from_slice(&len.to_le_bytes());
    let mut data = cranelift_module::DataDescription::new();
    data.set_custom_section("rustle_cov");
    data.set_align(8);
    data.set_used(true);
    data.define(record.into_boxed_slice());
    let id = module.declare_anonymous_data(true, false).unwrap();
    module.define_data(id, &data).unwrap();
    id
}

// Optimizations can erase all counters for a region. Preserve a zero
// entry instead of dropping that region from the report denominator.
pub(crate) fn native_missing_regions<'tcx>(
    tcx: TyCtxt<'tcx>,
    module: &mut dyn Module,
    items: &[(
        rustc_middle::mono::MonoItem<'tcx>,
        rustc_middle::mono::MonoItemData,
    )],
    dead_code_cgu: bool,
) {
    use rustc_data_structures::fx::{FxHashSet, FxIndexMap};
    use rustc_middle::mir::coverage::{CoverageKind, MappingKind};
    use rustc_middle::mono::MonoItem;

    let mut bodies = FxIndexMap::default();
    let mut counters = FxHashSet::default();
    for &(item, _) in items {
        let MonoItem::Fn(instance) = item else {
            continue;
        };
        let body = tcx.instance_mir(instance.def);
        bodies.insert(instance.def_id(), body);
        for stmt in body.basic_blocks.iter().flat_map(|bb| &bb.statements) {
            let StatementKind::Coverage(CoverageKind::VirtualCounter { bcb }) = stmt.kind else {
                continue;
            };
            let origin = stmt
                .source_info
                .scope
                .inlined_instance(&body.source_scopes)
                .unwrap_or(instance);
            counters.insert((origin.def_id(), bcb));
            bodies
                .entry(origin.def_id())
                .or_insert_with(|| tcx.instance_mir(origin.def));
        }
    }
    // This CGU may contain no executable functions. Include bodies with
    // no monomorphizations (including unused generic functions) once,
    // without instantiating their generics or generating machine code.
    if dead_code_cgu {
        let mono = &tcx.collect_and_partition_mono_items(()).all_mono_items;
        for &def in tcx.mir_keys(()) {
            let id = def.to_def_id();
            if !mono.contains(&id) && tcx.is_eligible_for_coverage(def) {
                bodies.entry(id).or_insert_with(|| tcx.optimized_mir(id));
            }
        }
    }
    let mut record = vec![0u8; 16];
    for (def, body) in bodies {
        if let Some(info) = &body.coverage_mir_info {
            for mapping in &info.mappings {
                if let MappingKind::Code { bcb } = mapping.kind
                    && !counters.contains(&(def, bcb))
                {
                    native_region(tcx, &mut record, mapping.span);
                }
            }
        }
    }
    if record.len() > 16 {
        native_record(module, record);
    }
}

fn native_region(tcx: TyCtxt<'_>, record: &mut Vec<u8>, span: Span) {
    use rustc_span::{Pos, RemapPathScopeComponents};
    if span.is_dummy() || span.is_empty() {
        return;
    }
    let map = tcx.sess.source_map();
    let (Ok(start), Ok(end)) = (map.lookup_line(span.lo()), map.lookup_line(span.hi())) else {
        return;
    };
    let file = start.sf;
    if file.start_pos != end.sf.start_pos {
        return;
    }
    let rustc_span::FileName::Real(source) = &file.name else {
        return;
    };
    let (directory, path) = source.embeddable_name(RemapPathScopeComponents::DEBUGINFO);
    let filename = directory.join(path);
    let filename = filename.as_os_str().as_encoded_bytes();
    // Zero-based UTF-8 byte columns, one-based line numbers.
    let low = (file.relative_position(span.lo()) - file.lines()[start.line]).to_usize();
    let high = (file.relative_position(span.hi()) - file.lines()[end.line]).to_usize();
    let first = map.doctest_offset_line(&file.name, start.line + 1);
    let last = map.doctest_offset_line(&file.name, end.line + 1);
    if first == 0 || last < first {
        return;
    }
    for value in [first, low, last, high, filename.len()] {
        record.extend_from_slice(&(value as u64).to_le_bytes());
    }
    record.extend_from_slice(filename);
    record.resize(record.len().next_multiple_of(8), 0);
}
