// A record holds a naturally aligned hit count, record size, followed by
// the source locations associated with a single virtual coverage block.
// Keep relocations out of the table so a PIE can dump it directly.
fn native_counter<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    scope: mir::SourceScope,
    kind: &mir::coverage::CoverageKind,
) {
    use cranelift_codegen::ir::AtomicRmwOp;
    use rustc_middle::mir::coverage::CoverageKind;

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
    native_regions(fx.tcx, &mut record, instance.def_id(), info, |id| id == bcb);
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
    use rustc_middle::mir::coverage::CoverageKind;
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
            native_regions(tcx, &mut record, def, info, |bcb| {
                !counters.contains(&(def, bcb))
            });
        }
    }
    if record.len() > 16 {
        native_record(module, record);
    }
}

// Source columns are UTF-8 byte offsets within a rustc source file, bounded
// by u32. Reserve the high two bits of the first column for record kinds.
// Regular source records remain byte-for-byte compatible.
enum RegionKind {
    Code,
    True,
    False,
    Function(DefId),
}

fn native_regions(
    tcx: TyCtxt<'_>,
    record: &mut Vec<u8>,
    def: DefId,
    info: &mir::coverage::CoverageMirInfo,
    include: impl Fn(mir::coverage::BasicCoverageBlock) -> bool,
) {
    use mir::coverage::{MappingKind, START_BCB};
    // The compiler's discard test must cover both live virtual counters
    // and zero-count mappings emitted by the dead-code CGU.
    let options = &tcx.sess.opts.unstable_opts.coverage_options;
    if options.discard_all_spans_in_codegen {
        return;
    }
    // START_BCB has no predecessors. Its virtual counter executes exactly
    // once per invocation, even when a loop backedge hits the same line.
    // There can be several mappings for it but only one function record.
    let mut entry = None;
    for mapping in &info.mappings {
        match mapping.kind {
            MappingKind::Code { bcb } => {
                if include(bcb) {
                    if bcb == START_BCB {
                        entry.get_or_insert(mapping.span);
                    }
                    native_region(tcx, record, mapping.span, RegionKind::Code);
                }
            }
            MappingKind::Branch {
                true_bcb,
                false_bcb,
            } => {
                if include(true_bcb) {
                    native_region(tcx, record, mapping.span, RegionKind::True);
                }
                if include(false_bcb) {
                    native_region(tcx, record, mapping.span, RegionKind::False);
                }
            }
        }
    }
    if let Some(span) = entry {
        native_region(tcx, record, span, RegionKind::Function(def));
    }
}

fn native_region(tcx: TyCtxt<'_>, record: &mut Vec<u8>, span: Span, kind: RegionKind) {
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
    // Standalone doctests arrive on stdin with the original source
    // filename and a signed line offset for rustdoc's generated wrapper.
    let (source, offset) = match &file.name {
        rustc_span::FileName::Real(source) => (source, 0),
        rustc_span::FileName::DocTest(source, offset) => (source, *offset),
        _ => return,
    };
    // rustc already embeds the compilation directory for relative inputs.
    // Joining it again duplicates workspace members after a relative remap.
    let (_, filename) = source.embeddable_name(RemapPathScopeComponents::COVERAGE);
    let filename = filename.as_os_str().as_encoded_bytes();
    // Zero-based UTF-8 byte columns, one-based line numbers.
    let low = (file.relative_position(span.lo()) - file.lines()[start.line]).to_usize();
    let high = (file.relative_position(span.hi()) - file.lines()[end.line]).to_usize();
    // A generated prologue can precede line one in the original file.
    // Do not let a negative offset wrap to a huge unsigned line number.
    let Some(first) = (start.line + 1).checked_add_signed(offset) else {
        return;
    };
    let Some(last) = (end.line + 1).checked_add_signed(offset) else {
        return;
    };
    if first == 0 || last < first || last > u32::MAX as usize {
        return;
    }
    let (tag, function) = match kind {
        RegionKind::Code => (0u64, None),
        RegionKind::True => (1, None),
        RegionKind::False => (2, None),
        RegionKind::Function(def) => {
            // A source definition groups monomorphizations and inlined
            // copies. Def paths distinguish closures and sibling impls
            // without embedding unremapped file names in the identifier.
            let path = tcx.def_path(def).to_string_no_crate_verbose();
            let krate = tcx.crate_name(def.krate);
            // Separate snippets in the same file often share a crate
            // name and a main function. Do not combine their hit counts.
            let name = if matches!(&file.name, rustc_span::FileName::DocTest(..)) {
                // rustdoc's generated inner main can contain its source
                // filename even with coverage-only path remapping. Match
                // the pinned wrapper declaration, including nested items
                // in its def path. Leave user-defined mains unchanged.
                let mut name = format!("{krate}{path}@{first}");
                if name.contains("::_doctest_main_")
                    && let Some(src) = &file.src
                    && let Some(id) = src.lines().find_map(|line| {
                        line.strip_prefix("fn main() { #[allow(non_snake_case)] fn _doctest_main_")?
                            .split_once("()")
                            .map(|(id, _)| id)
                    })
                {
                    name = name.replacen(&format!("::_doctest_main_{id}"), "::_doctest_main", 1);
                }
                name
            } else {
                format!("{krate}{path}")
            };
            (3, Some(name))
        }
    };
    let tagged = (low as u64) | (tag << 62);
    let size = filename.len() + function.as_ref().map_or(0, |name| name.len() + 1);
    for value in [first as u64, tagged, last as u64, high as u64, size as u64] {
        record.extend_from_slice(&value.to_le_bytes());
    }
    record.extend_from_slice(filename);
    if let Some(name) = function {
        record.push(0);
        record.extend_from_slice(name.as_bytes());
    }
    record.resize(record.len().next_multiple_of(8), 0);
}
