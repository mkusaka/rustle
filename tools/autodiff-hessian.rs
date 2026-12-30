//! One forward direction through a reverse wrapper over a fixed array.
//! Preserve both accumulated adjoints and the forward tangents of those
//! adjoints. Validate the complete wrapper before emitting any stores.
use super::*;

fn noise(stmt: &Statement<'_>) -> bool {
    matches!(stmt.kind, StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop)
}

fn unit(stmt: &Statement<'_>) -> bool {
    matches!(&stmt.kind, StatementKind::Assign(a) if a.0.as_local() == Some(mir::RETURN_PLACE)
        && matches!(a.1, Rvalue::Use(Operand::Constant(_), _)))
}

fn arg(op: &Operand<'_>, i: usize) -> bool {
    op.place().and_then(|p| p.as_local()).is_some_and(|l| l.index() == i + 1)
}

fn function<'tcx>(tcx: TyCtxt<'tcx>, id: DefId) -> Option<&'tcx Body<'tcx>> {
    if tcx.def_kind(id) != rustc_hir::def::DefKind::Fn || tcx.generics_of(id).count() != 0
        || !tcx.is_mir_available(id) { return None; }
    let body = tcx.optimized_mir(id);
    body.local_decls[mir::RETURN_PLACE].ty.is_unit().then_some(body)
}

// Accept either a single call forwarding all four arguments to the
// reverse wrapper or the same wrapper already inlined by MIR.
fn inner<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, outer: &'tcx Body<'tcx>,
) -> Option<&'tcx Body<'tcx>> {
    let tcx = fx.tcx;
    let mut body = outer;
    let mut called = None;
    for _ in 0..2 {
        let first = &body.basic_blocks[mir::START_BLOCK];
        let TerminatorKind::Call { func, args, target: Some(target), destination, .. } =
            &first.terminator().kind else { return None };
        let last = &body.basic_blocks[*target];
        if !matches!(last.terminator().kind, TerminatorKind::Return)
            || !last.statements.iter().all(|s| noise(s) || unit(s))
            || !body.local_decls[destination.as_local()?].ty.is_unit() { return None; }
        let (callee, _) = func.const_fn_def()?;
        let mut statements = first.statements.iter().filter(|s| !noise(s));
        if tcx.intrinsic(callee).is_none() {
            if called.is_some() || statements.next().is_some() || args.len() != 4
                || !args.iter().enumerate().all(|(i, a)| arg(&a.node, i)) { return None; }
            body = function(tcx, callee)?;
            if body.arg_count != 4 || body.args_iter().any(|l| body.local_decls[l].ty != outer.local_decls[l].ty) {
                return None;
            }
            called = Some(callee);
            continue;
        }
        if tcx.item_name(callee) != rustc_span::sym::autodiff || args.len() != 3 { return None; }
        let (wrapper, _) = args[1].node.const_fn_def()?;
        if called.is_some_and(|id| id != wrapper) { return None; }
        let attrs = find_attr!(tcx, wrapper, RustcAutodiff(attr) => attr.clone()).flatten()?;
        if !attrs.mode.is_rev() || attrs.width != 1 || attrs.ret_activity != DiffActivity::None
            || !attrs.input_activity.iter().copied().eq([DiffActivity::Duplicated; 2]) { return None; }
        let StatementKind::Assign(source) = &statements.next()?.kind else { return None };
        let StatementKind::Assign(tuple) = &statements.next()?.kind else { return None };
        if statements.next().is_some() || source.0 != args[0].node.place()? || tuple.0 != args[2].node.place()? {
            return None;
        }
        let Rvalue::Aggregate(kind, fields) = &tuple.1 else { return None };
        if !matches!(&**kind, mir::AggregateKind::Tuple) || fields.len() != 4
            || !fields.iter().enumerate().all(|(i, op)| arg(op, i)) { return None; }
        let item = static_item(fx, body, source.0.as_local()?)?;
        let primal = function(tcx, resolve_item(fx, item)?.def_id())?;
        if primal.arg_count != 2 || [1, 3].iter().enumerate().any(|(i, &j)|
            primal.local_decls[mir::Local::from_usize(i + 1)].ty != outer.local_decls[mir::Local::from_usize(j)].ty)
        { return None; }
        return Some(primal);
    }
    None
}

// Build f and Df[v] in a single graph. The direction v is a constant
// during the reverse sweeps, so grad(Df[v]) is the Hessian-vector product.
#[derive(Clone, Copy)]
struct Pair(ScalarValue, Option<ScalarValue>);

fn evaluate_pair<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, ty: Ty<'tcx>,
    inputs: &[Pair], graph: &mut Graph,
) -> Option<Pair> {
    let mut locals = vec![None; body.local_decls.len()];
    let mut result = None;
    let mut block = mir::START_BLOCK;
    for _ in 0..body.basic_blocks.len() {
        let data = &body.basic_blocks[block];
        for stmt in &data.statements {
            if noise(stmt) || unit(stmt) { continue; }
            let StatementKind::Assign(a) = &stmt.kind else { return None };
            let (dest, rhs) = &**a;
            if dest.ty(body, fx.tcx).ty != ty {
                if dest.as_local()?.index() <= 2 || !matches!(rhs,
                    Rvalue::Use(Operand::Constant(_), _) | Rvalue::BinaryOp(BinOp::Lt, _)) { return None; }
                continue;
            }
            let mut load = |op: &Operand<'tcx>| -> Option<Pair> {
                if op.ty(body, fx.tcx) != ty { return None; }
                if op.constant().is_some() {
                    return Some(Pair(ScalarValue(codegen_operand(fx, op).load_scalar(fx), None), None));
                }
                let p = op.place()?;
                if p.local.index() != 1 { return locals[p.as_local()?.index()]; }
                let i = match &p.projection[..] {
                    [PlaceElem::Deref, PlaceElem::Index(l)] => index_local(fx, body, *l)?,
                    [PlaceElem::Deref, PlaceElem::ConstantIndex { offset, from_end: false, .. }] => *offset,
                    _ => return None,
                };
                inputs.get(usize::try_from(i).ok()?).copied()
            };
            let pair = match rhs {
                Rvalue::Use(op, _) => load(op)?,
                Rvalue::BinaryOp(op @ (BinOp::Add | BinOp::Sub | BinOp::Mul), operands) => {
                    let Pair(x, mut a) = load(&operands.0)?;
                    let Pair(y, mut b) = load(&operands.1)?;
                    let p = binary(fx, graph, *op, x, y)?;
                    if *op == BinOp::Mul {
                        if let Some(v) = a { a = Some(binary(fx, graph, BinOp::Mul, v, y)?); }
                        if let Some(v) = b { b = Some(binary(fx, graph, BinOp::Mul, x, v)?); }
                    }
                    let d = match (a, b) {
                        (Some(u), Some(v)) => binary(fx, graph, if *op == BinOp::Sub { BinOp::Sub } else { BinOp::Add }, u, v),
                        (None, Some(v)) if *op == BinOp::Sub =>
                            Some(graph.record(negate_float(fx, v.0), v.edge(Weight::Neg), None, None)),
                        _ => a.or(b),
                    };
                    Pair(p, d)
                }
                _ => return None,
            };
            if dest.local.index() == 2 && matches!(&dest.projection[..], [PlaceElem::Deref]) {
                if result.replace(pair).is_some() { return None; }
            } else {
                locals[dest.as_local()?.index()] = Some(pair);
            }
            if graph.0.len() > 1024 { return None; }
        }
        block = match &data.terminator().kind {
            TerminatorKind::Return => return result,
            TerminatorKind::Goto { target, .. } => *target,
            TerminatorKind::Assert { target, cond, expected, msg, .. }
                if matches!(&**msg, AssertKind::BoundsCheck { .. }) && proven(fx, body, cond)? == *expected => *target,
            _ => return None,
        };
    }
    None
}

pub(super) fn forward_reverse<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, instance: Instance<'tcx>, tuple: CValue<'tcx>,
) -> Option<()> {
    let tcx = fx.tcx;
    let outer = function(tcx, instance.def_id())?;
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { return None };
    if fields.len() != 8 || outer.arg_count != 4 { return None; }
    let ty::Ref(_, array, _) = *fields[0].kind() else { return None };
    let ty::Array(ty, count) = *array.kind() else { return None };
    let n = count.try_to_target_usize(tcx)?;
    if !(1..=32).contains(&n) || (ty != tcx.types.f32 && ty != tcx.types.f64) { return None; }
    for (i, field) in fields.iter().enumerate() {
        let ty::Ref(_, target, m) = *field.kind() else { return None };
        if m.is_mut() != (i >= 2) || target != (if i < 4 { array } else { ty })
            || outer.local_decls[mir::Local::from_usize(1 + i / 2)].ty != field { return None; }
    }
    let body = inner(fx, outer)?;
    let (ptr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(ptr, tuple.layout());
    let slots: Vec<_> = (0..8).map(|i| {
        let addr = tuple.value_field(fx, FieldIdx::from_usize(i)).load_scalar(fx);
        CPlace::for_ptr(Pointer::new(addr), fx.layout_of(if i < 4 { array } else { ty }))
    }).collect();
    let mut graph = Graph::default();
    let mut inputs = Vec::new();
    let mut outputs = Vec::new();
    for i in 0..n {
        let ix = fx.bcx.ins().iconst(fx.pointer_type, i as i64);
        let x = slots[0].place_index(fx, ix).to_cvalue(fx).load_scalar(fx);
        let v = slots[1].place_index(fx, ix).to_cvalue(fx).load_scalar(fx);
        inputs.push(Pair(graph.input(x), Some(ScalarValue(v, None))));
        outputs.push((slots[2].place_index(fx, ix), slots[3].place_index(fx, ix)));
    }
    let Pair(p, d) = evaluate_pair(fx, body, ty, &inputs, &mut graph)?;
    let zero = if ty == tcx.types.f32 { fx.bcx.ins().f32const(0.0) } else { fx.bcx.ins().f64const(0.0) };
    let seed = slots[6].to_cvalue(fx).load_scalar(fx);
    let dseed = slots[7].to_cvalue(fx).load_scalar(fx);
    let mut sweep = |fx: &mut FunctionCx<'_, '_, 'tcx>, result, seed, tangent| {
        for node in &mut graph.0 { node.derivative = None; }
        graph.reverse(fx, result, seed);
        for (i, &(gradient, direction)) in outputs.iter().enumerate() {
            let Some(delta) = graph.0[i].derivative else { continue };
            let place = if tangent { direction } else { gradient };
            let old = place.to_cvalue(fx).load_scalar(fx);
            let next = arithmetic(fx, BinOp::Add, old, delta.value);
            place.write_cvalue(fx, CValue::by_val(next, place.layout()));
        }
    };
    // g += s grad(f); dg += ds grad(f) + s Hessian(f) v.
    sweep(fx, p, seed, false);
    sweep(fx, p, dseed, true);
    if let Some(d) = d { sweep(fx, d, seed, true); }
    for (slot, value) in slots[4..].iter().zip([p.0, d.map_or(zero, |d| d.0), zero, zero]) {
        slot.write_cvalue(fx, CValue::by_val(value, slot.layout()));
    }
    Some(())
}
