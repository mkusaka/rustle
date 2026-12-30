//! Fixed-index forward stores into a mutable slice. The original primal
//! runs once, including its panics. Replay only immutable reads and float
//! operations for the tangent stores. Never read a primal destination.
use super::*;

type Slice = (Value, Value);

fn lanes(
    fx: &mut FunctionCx<'_, '_, '_>, fields: &[Slice], width: usize, packed: bool, size: i64,
) -> Vec<Slice> {
    if !packed { return fields[1..].to_vec(); }
    let n = fields[0].1;
    let (base, len) = fields[1];
    // Check before multiplying. A packed direction spans the full primal
    // slice length, not just its accessed prefix.
    let count = fx.bcx.ins().iconst(fx.pointer_type, width as i64);
    let capacity = fx.bcx.ins().udiv(len, count);
    let ok = fx.bcx.ins().icmp(IntCC::UnsignedLessThanOrEqual, n, capacity);
    require_slice_bounds(fx, ok, n, capacity);
    (0..width).map(|lane| {
        let scale = fx.bcx.ins().iconst(fx.pointer_type, size * lane as i64);
        let offset = fx.bcx.ins().imul(n, scale);
        (fx.bcx.ins().iadd(base, offset), n)
    }).collect()
}

fn index<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, place: Place<'tcx>,
) -> Option<Value> {
    let n = match &place.projection[..] {
        [PlaceElem::Deref, PlaceElem::Index(local)] => index_local(fx, body, *local)?,
        [PlaceElem::Deref, PlaceElem::ConstantIndex { offset, from_end: false, .. }] => *offset,
        _ => return None,
    };
    Some(fx.bcx.ins().iconst(fx.pointer_type, n as i64))
}

pub(super) fn forward<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, instance: Instance<'tcx>, tuple: CValue<'tcx>,
    width: usize, packed: bool, span: Span,
) -> Option<()> {
    let tcx = fx.tcx;
    let def = instance.def_id();
    if !matches!(tcx.def_kind(def), rustc_hir::def::DefKind::Fn)
        || !tcx.is_mir_available(def) || tcx.generics_of(def).count() != 0 { return None; }
    let body = tcx.optimized_mir(def);
    if body.arg_count != 2 || !body.local_decls[mir::RETURN_PLACE].ty.is_unit()
        || rustc_data_structures::graph::is_cyclic(&body.basic_blocks) { return None; }
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { return None };
    let stride = if packed { 2 } else { width + 1 };
    if fields.len() != stride * 2 { return None; }
    let ty::Ref(_, target, _) = *fields[0].kind() else { return None };
    let ty::Slice(ty) = *target.kind() else { return None };
    if ty != tcx.types.f32 && ty != tcx.types.f64 { return None; }
    for (i, field) in fields.iter().enumerate() {
        let ty::Ref(_, slice, m) = *field.kind() else { return None };
        if slice != target || m.is_mut() != (i >= stride)
            || field != body.local_decls[mir::Local::from_usize(1 + i / stride)].ty { return None; }
    }
    let (ptr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(ptr, tuple.layout());
    let args: Vec<_> = (0..fields.len()).map(|i|
        tuple.value_field(fx, FieldIdx::from_usize(i)).load_scalar_pair(fx)).collect();
    let (src, dst) = args.split_at(stride);
    let callee = fx.get_function_ref(instance);
    let sig = &fx.bcx.func.dfg.signatures[fx.bcx.func.dfg.ext_funcs[callee].signature];
    if sig.params.len() != 4 || sig.params.iter().any(|p| p.value_type != fx.pointer_type)
        || !sig.returns.is_empty() { return None; }
    crate::abi::codegen_call_with_unwind_action(fx, span, crate::abi::CallTarget::Direct(callee),
        mir::UnwindAction::Continue, &[src[0].0, src[0].1, dst[0].0, dst[0].1], None);
    let layout = fx.layout_of(ty);
    let size = layout.size.bytes() as i64;
    let seeds = lanes(fx, src, width, packed, size);
    let outputs = lanes(fx, dst, width, packed, size);
    let mut graph = Graph::default();
    let mut locals = vec![None; body.local_decls.len()];
    let mut stores = Vec::new();
    let mut block = mir::START_BLOCK;
    for _ in 0..body.basic_blocks.len() {
        let data = &body.basic_blocks[block];
        for stmt in &data.statements {
            if matches!(stmt.kind, StatementKind::StorageLive(_) | StatementKind::StorageDead(_)
                | StatementKind::Nop) { continue; }
            let StatementKind::Assign(a) = &stmt.kind else { return None };
            let (dest, rhs) = &**a;
            // Integer and pointer temporaries only serve the bounds checks
            // and assertions already performed by the primal. Data reads
            // below require independent literal indices.
            if dest.ty(body, tcx).ty != ty {
                if dest.as_local() == Some(mir::RETURN_PLACE) && matches!(rhs, Rvalue::Use(Operand::Constant(_), _)) { continue; }
                if dest.as_local()?.index() <= 2 { return None; }
                continue;
            }
            let mut load = |op: &Operand<'tcx>| -> Option<ScalarValue> {
                if op.ty(body, tcx) != ty { return None; }
                if op.constant().is_some() {
                    return Some(ScalarValue(codegen_operand(fx, op).load_scalar(fx), None));
                }
                let p = op.place()?;
                if p.local.index() != 1 { return locals[p.as_local()?.index()]; }
                let i = index(fx, body, p)?;
                let addr = slice_address(fx, src[0], i, size);
                let input = graph.input(CValue::by_ref(Pointer::new(addr), layout).load_scalar(fx));
                let shadows = seeds.iter().map(|&s| slice_address(fx, s, i, size)).collect();
                let ty::Float(format) = *ty.kind() else { return None };
                graph.1.push(IndirectInput { node: input.1?, format, shadows });
                Some(input)
            };
            let value = match rhs {
                Rvalue::Use(op, _) => load(op)?,
                Rvalue::BinaryOp(op, pair) => {
                    let a = load(&pair.0)?;
                    let b = load(&pair.1)?;
                    binary(fx, &mut graph, *op, a, b)?
                }
                _ => return None,
            };
            if dest.local.index() == 2 {
                stores.push((index(fx, body, *dest)?, value));
            } else {
                locals[dest.as_local()?.index()] = Some(value);
            }
            if stores.len() > 128 || graph.0.len() > 1024 { return None; }
        }
        block = match &data.terminator().kind {
            TerminatorKind::Return if !stores.is_empty() => {
                for (lane, &out) in outputs.iter().enumerate() {
                    graph.forward(fx, &[], lane);
                    for &(i, result) in &stores {
                        let value = match result.1.and_then(|k| graph.0[k].derivative) {
                            Some(d) => d.value(fx),
                            None if ty == tcx.types.f32 => fx.bcx.ins().f32const(0.0),
                            None => fx.bcx.ins().f64const(0.0),
                        };
                        let ptr = slice_address(fx, out, i, size);
                        CPlace::for_ptr(Pointer::new(ptr), layout).write_cvalue(fx, CValue::by_val(value, layout));
                    }
                }
                return Some(());
            }
            TerminatorKind::Goto { target, .. } | TerminatorKind::Assert { target, .. } => *target,
            TerminatorKind::SwitchInt { discr, targets } if discr.ty(body, tcx) == tcx.types.bool => {
                let failure = &body.basic_blocks[targets.target_for_value(0)];
                let TerminatorKind::Call { target: None, .. } = &failure.terminator().kind else { return None };
                targets.target_for_value(1)
            }
            _ => return None,
        };
    }
    None
}
