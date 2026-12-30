//! Bounded map/sum reductions over fixed arrays, including overlapping
//! slice windows. Evaluate the actual closure MIR once per input window.
use super::*;

#[derive(Clone, Copy)]
enum Slot {
    Slice,
    Ptr,
    End,
    Iter(usize),
    Closure(DefId),
    Mapped(usize, DefId),
    Adapter(DefId),
    Sum(usize, DefId, usize),
    Index(usize),
    Capture,
    Float(ScalarValue),
}

impl Slot {
    fn float(self) -> Option<ScalarValue> {
        if let Self::Float(v) = self { Some(v) } else { None }
    }
    fn index(self) -> Option<usize> {
        if let Self::Index(n) = self { Some(n) } else { None }
    }
}

fn core(tcx: TyCtxt<'_>, id: DefId, method: &str) -> bool {
    !id.is_local() && tcx.crate_name(id.krate).as_str() == "core"
        && tcx.opt_item_name(id).is_some_and(|s| s.as_str() == method)
}

fn iterator(tcx: TyCtxt<'_>, id: DefId, method: &str) -> bool {
    let Some(trait_id) = tcx.trait_of_assoc(id) else { return false };
    core(tcx, id, method) && Some(trait_id) == tcx.lang_items().iterator_trait()
}

fn outer(body: &Body<'_>, mut scope: mir::SourceScope) -> Option<DefId> {
    let mut id = None;
    loop {
        let data = &body.source_scopes[scope];
        if let Some((instance, _)) = data.inlined { id = Some(instance.def_id()); }
        let Some(parent) = data.parent_scope else { return id };
        scope = parent;
    }
}

fn element(p: Place<'_>, slots: &[Option<Slot>]) -> Option<usize> {
    match &p.projection[..] {
        [PlaceElem::Deref, PlaceElem::Index(i)] => slots[i.index()]?.index(),
        [PlaceElem::Deref, PlaceElem::ConstantIndex { offset, from_end: false, .. }] =>
            usize::try_from(*offset).ok(),
        _ => None,
    }
}

fn get<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, slots: &[Option<Slot>], op: &Operand<'tcx>,
) -> Option<Slot> {
    if let Some(p) = op.place() {
        slots[p.as_local()?.index()]
    } else {
        if op.ty(body, fx.tcx) != fx.tcx.types.usize { return None; }
        let (value, _) = crate::constant::eval_mir_constant(fx, op.constant()?);
        Some(Slot::Index(usize::try_from(value.try_to_target_usize(fx.tcx)?).ok()?))
    }
}

fn checked_target<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, slots: &[Option<Slot>],
    term: &TerminatorKind<'tcx>,
) -> Option<BasicBlock> {
    match term {
        TerminatorKind::Goto { target, .. } => Some(*target),
        TerminatorKind::Assert { msg, target, expected: true, .. } => {
            let AssertKind::BoundsCheck { len, index } = &**msg else { return None };
            let n = get(fx, body, slots, index)?.index()?;
            (n < get(fx, body, slots, len)?.index()?).then_some(*target)
        }
        _ => None,
    }
}

fn mapper<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, graph: &mut Graph, ty: Ty<'tcx>, id: DefId,
    item: &[ScalarValue], capture: &[ScalarValue], fuel: &mut usize,
) -> Option<ScalarValue> {
    use Slot::*;
    let tcx = fx.tcx;
    let body = tcx.optimized_mir(id);
    if body.arg_count != 2 || body.local_decls[mir::RETURN_PLACE].ty != ty { return None; }
    let mut slots = vec![None; body.local_decls.len()];
    let mut block = mir::START_BLOCK;
    loop {
        let data = &body.basic_blocks[block];
        *fuel = fuel.checked_sub(data.statements.len() + 1)?;
        for stmt in &data.statements {
            let StatementKind::Assign(a) = &stmt.kind else {
                if matches!(stmt.kind, StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop) {
                    continue;
                }
                return None;
            };
            let dst = a.0.as_local()?;
            let mut load = |op: &Operand<'tcx>| -> Option<Slot> {
                if let Some(p) = op.place() {
                    if p.local.index() == 1 && matches!(&p.projection[..],
                        [PlaceElem::Deref, PlaceElem::Field(i, _)] if i.index() == 0)
                    {
                        return Some(Capture);
                    }
                    if p.local.index() == 2 {
                        let i = if matches!(&p.projection[..], [PlaceElem::Deref]) && item.len() == 1 {
                            0
                        } else { element(p, &slots)? };
                        return Some(Float(*item.get(i)?));
                    }
                    if matches!(slots[p.local.index()], Some(Capture)) {
                        return Some(Float(*capture.get(element(p, &slots)?)?));
                    }
                } else if op.ty(body, tcx) == ty && op.constant().is_some() {
                    return Some(Float(ScalarValue(codegen_operand(fx, op).load_scalar(fx), None)));
                }
                get(fx, body, &slots, op)
            };
            let value = match &a.1 {
                Rvalue::Use(op, _) => load(op)?,
                Rvalue::UnaryOp(UnOp::PtrMetadata, op)
                    if op.place()?.as_local()?.index() == 2 => Index(item.len()),
                Rvalue::BinaryOp(BinOp::Lt, pair) => Index(usize::from(
                    load(&pair.0)?.index()? < load(&pair.1)?.index()?)),
                Rvalue::BinaryOp(op, pair) => {
                    let x = load(&pair.0)?.float()?;
                    let y = load(&pair.1)?.float()?;
                    Float(binary(fx, graph, *op, x, y)?)
                }
                _ => return None,
            };
            slots[dst.index()] = Some(value);
        }
        let term = &data.terminator().kind;
        block = match term {
            TerminatorKind::Return => return slots[0]?.float(),
            TerminatorKind::Call { func, args, destination, target: Some(next), .. } if args.len() == 2 => {
                let (id, _) = func.const_fn_def()?;
                if args[0].node.ty(body, tcx) != ty { return None; }
                let x = get(fx, body, &slots, &args[0].node)?.float()?;
                let y = power_call(fx, graph, ty, body, id, x, &args[1].node)?;
                slots[destination.as_local()?.index()] = Some(Float(y));
                *next
            }
            _ => checked_target(fx, body, &slots, term)?,
        };
    }
}

// Match actual Iterator lang items and core inlining scopes. An arbitrary
// fold, custom iterator or unrelated side effect cannot replace a sum.
fn plan<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, n: usize, outputs: usize,
) -> Option<Vec<(usize, DefId)>> {
    use Slot::*;
    let tcx = fx.tcx;
    let mut slots = vec![None; body.local_decls.len()];
    let mut result = Vec::new();
    let mut produced = 0;
    let mut block = mir::START_BLOCK;
    for _ in 0..body.basic_blocks.len() {
        let data = &body.basic_blocks[block];
        for stmt in &data.statements {
            let StatementKind::Assign(a) = &stmt.kind else {
                if matches!(stmt.kind, StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop) {
                    continue;
                }
                return None;
            };
            let load = |op: &Operand<'tcx>| get(fx, body, &slots, op);
            if a.0.local.index() == 3 {
                if element(a.0, &slots)? != result.len() { return None; }
                let Rvalue::Use(op, _) = &a.1 else { return None };
                let Sum(width, id, ordinal) = load(op)? else { return None };
                if ordinal != result.len() { return None; }
                result.push((width, id));
                continue;
            }
            let dst = a.0.as_local()?;
            if dst == mir::RETURN_PLACE && matches!(&a.1, Rvalue::Use(Operand::Constant(_), _)) { continue; }
            if dst.index() <= 3 { return None; }
            let scope = outer(body, stmt.source_info.scope);
            let value = match &a.1 {
                Rvalue::Cast(CastKind::PointerCoercion(PointerCoercion::Unsize, _), op, _)
                    if op.place()?.as_local()?.index() == 1 => Slice,
                Rvalue::Use(op, _) => load(op)?,
                Rvalue::BinaryOp(BinOp::Lt, pair) => Index(usize::from(
                    load(&pair.0)?.index()? < load(&pair.1)?.index()?)),
                Rvalue::RawPtr(_, p) if matches!(&p.projection[..], [PlaceElem::Deref])
                    && matches!(slots[p.local.index()], Some(Slice)) && core(tcx, scope?, "iter") => Ptr,
                Rvalue::Cast(CastKind::Transmute | CastKind::PtrToPtr, op, _) if core(tcx, scope?, "iter") =>
                    load(op)?,
                Rvalue::BinaryOp(BinOp::Offset, pair) if core(tcx, scope?, "iter")
                    && matches!(load(&pair.0)?, Ptr) && load(&pair.1)?.index()? == n => End,
                Rvalue::Aggregate(kind, fields) => {
                    let field = |i| &fields[FieldIdx::from_usize(i)];
                    match &**kind {
                        mir::AggregateKind::Closure(id, _) if fields.len() == 1
                            && field(0).place()?.as_local()?.index() == 2
                            && id.is_local() && tcx.is_mir_available(*id) => Closure(*id),
                        mir::AggregateKind::Closure(id, _) if fields.len() == 2 && !id.is_local()
                            && iterator(tcx, scope?, "sum") && field(0).constant().is_some() => {
                            let Closure(id) = load(field(1))? else { return None };
                            Adapter(id)
                        }
                        mir::AggregateKind::Adt(..) if fields.len() == 3 && core(tcx, scope?, "iter")
                            && matches!(load(field(0))?, Ptr) && matches!(load(field(1))?, End) => Iter(1),
                        mir::AggregateKind::Adt(..) if fields.len() == 2 && core(tcx, scope?, "windows")
                            && matches!(load(field(0))?, Slice) => {
                            let (v, _) = crate::constant::eval_mir_constant(fx, field(1).constant()?);
                            Iter(usize::try_from(v.try_to_target_usize(tcx)?).ok()?)
                        }
                        _ => return None,
                    }
                }
                _ => return None,
            };
            slots[dst.index()] = Some(value);
        }
        let term = data.terminator();
        block = match &term.kind {
            TerminatorKind::Return => return (result.len() == outputs && produced == outputs).then_some(result),
            TerminatorKind::Call { func, args, destination, target: Some(next), .. } => {
                let (id, _) = func.const_fn_def()?;
                let arg = |i: usize| get(fx, body, &slots, &args.get(i)?.node);
                let value = match arg(0)? {
                    Slice if args.len() == 1 && core(tcx, id, "iter") => Iter(1),
                    Slice if args.len() == 2 && core(tcx, id, "windows") => Iter(arg(1)?.index()?),
                    Iter(w) if args.len() == 2 && iterator(tcx, id, "map") => {
                        let Closure(closure) = arg(1)? else { return None };
                        Mapped(w, closure)
                    }
                    Mapped(w, closure) if args.len() == 1 && iterator(tcx, id, "sum") => Sum(w, closure, produced),
                    Iter(w) if args.len() == 3 && iterator(tcx, id, "fold")
                        && iterator(tcx, outer(body, term.source_info.scope)?, "sum") => {
                        let Adapter(closure) = arg(2)? else { return None };
                        Sum(w, closure, produced)
                    }
                    _ => return None,
                };
                // Even a discarded reduction may run arbitrary closure
                // effects. Require every sum to be consumed exactly once.
                if matches!(value, Sum(..)) { produced += 1; }
                let dst = destination.as_local()?;
                if dst.index() <= 3 { return None; }
                slots[dst.index()] = Some(value);
                *next
            }
            term => checked_target(fx, body, &slots, term)?,
        };
    }
    None
}

pub(super) fn lower<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, source: &Operand<'tcx>, tuple: CValue<'tcx>,
    ret: CPlace<'tcx>, width: usize,
) -> Option<()> {
    let tcx = fx.tcx;
    let def = primal(fx, source)?.def_id();
    if !matches!(tcx.def_kind(def), rustc_hir::def::DefKind::Fn) || tcx.generics_of(def).count() != 0
        || !tcx.is_mir_available(def) || !ret.layout().ty.is_unit() { return None; }
    let body = tcx.optimized_mir(def);
    if !body.local_decls[mir::RETURN_PLACE].ty.is_unit() || body.arg_count != 3 { return None; }
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { return None };
    if fields.len() != 3 + 2 * width { return None; }
    let mut ty = None;
    let mut index = 0;
    let mut arrays = Vec::new();
    for (i, local) in body.args_iter().enumerate() {
        let arg = body.local_decls[local].ty;
        let ty::Ref(_, target, m) = *arg.kind() else { return None };
        let ty::Array(elem, count) = *target.kind() else { return None };
        let n = count.try_to_target_usize(tcx)? as usize;
        if !(1..=16).contains(&n) || m.is_mut() != (i == 2)
            || !matches!(*elem.kind(), ty::Float(FloatTy::F32 | FloatTy::F64))
            || ty.replace(elem).is_some_and(|prev| prev != elem) || fields[index] != arg
        {
            return None;
        }
        arrays.push((target, n));
        index += 1;
        if i != 1 {
            for _ in 0..width {
                if !matches!(*fields[index].kind(), ty::Ref(_, t, m) if m.is_mut() && t == target) {
                    return None;
                }
                index += 1;
            }
        }
    }
    let ty = ty?;
    let n = arrays[0].1;
    let targets = plan(fx, body, n, arrays[2].1)?;
    if targets.iter().any(|&(w, _)| !(1..=n).contains(&w)) { return None; }
    let (addr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(addr, tuple.layout());
    let mut index = 0;
    let mut take = |fx: &mut FunctionCx<'_, '_, 'tcx>, array: usize| {
        let address = tuple.value_field(fx, FieldIdx::from_usize(index)).load_scalar(fx);
        index += 1;
        let (target, count) = arrays[array];
        let place = CPlace::for_ptr(Pointer::new(address), fx.layout_of(target));
        (0..count).map(|i| {
            let value = fx.bcx.ins().iconst(fx.pointer_type, i as i64);
            place.place_index(fx, value)
        }).collect::<Vec<_>>()
    };
    let mut graph = Graph::default();
    let inputs = take(fx, 0).into_iter().map(|p| graph.input(p.to_cvalue(fx).load_scalar(fx))).collect::<Vec<_>>();
    let gradients = (0..width).map(|_| take(fx, 0)).collect::<Vec<_>>();
    let capture = take(fx, 1).into_iter().map(|p| ScalarValue(p.to_cvalue(fx).load_scalar(fx), None)).collect::<Vec<_>>();
    let outputs = take(fx, 2);
    let seeds = (0..width).map(|_| take(fx, 2)).collect::<Vec<_>>();
    let zero = if ty == tcx.types.f32 { fx.bcx.ins().f32const(0.0) } else { fx.bcx.ins().f64const(0.0) };
    let minus_zero = fx.bcx.ins().fneg(zero);
    let mut fuel = 16384;
    for (i, (w, id)) in targets.into_iter().enumerate() {
        graph.0.truncate(n);
        let mut result = ScalarValue(minus_zero, None);
        for window in inputs.windows(w) {
            let item = mapper(fx, &mut graph, ty, id, window, &capture, &mut fuel)?;
            result = binary(fx, &mut graph, BinOp::Add, result, item)?;
        }
        outputs[i].write_cvalue(fx, CValue::by_val(result.0, outputs[i].layout()));
        for lane in 0..width {
            for node in &mut graph.0 { node.derivative = None; }
            let shadow = seeds[lane][i];
            let output = Output {
                ret, seed: Some(shadow.to_cvalue(fx).load_scalar(fx)), gradients: Vec::new(),
                shadows: inputs.iter().copied().zip(gradients[lane].iter().copied()).collect(),
                memory: None, forward_memory: Vec::new(), directions: Vec::new(), keep_primal: false,
            };
            emit_result(fx, ty, result, &mut graph, &output);
            shadow.write_cvalue(fx, CValue::by_val(zero, shadow.layout()));
        }
    }
    Some(())
}

fn power_call<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, graph: &mut Graph, ty: Ty<'tcx>,
    body: &Body<'tcx>, id: DefId, x: ScalarValue, exponent: &Operand<'tcx>,
) -> Option<ScalarValue> {
    let tcx = fx.tcx;
    let name = tcx.opt_item_name(id)?;
    if !((tcx.intrinsic(id).is_some() && matches!(name.as_str(), "powi" | "powif32" | "powif64"))
        || (!id.is_local() && tcx.crate_name(id.krate).as_str() == "std"
            && tcx.trait_of_assoc(id).is_none() && name.as_str() == "powi"))
        || exponent.ty(body, tcx) != tcx.types.i32 || exponent.constant().is_none()
    {
        return None;
    }
    let exp = codegen_operand(fx, exponent).load_scalar(fx);
    Some(power(fx, graph, x, exp, ty == tcx.types.f32))
}

// Evaluate a local scratch array initialized by a repeat, then reduced
// into a mutable scalar. All array indices and bounds must be static.
pub(super) fn local_sum<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, ty: Ty<'tcx>,
    inputs: &[ScalarValue], graph: &mut Graph,
) -> Option<ScalarValue> {
    use Slot::*;
    let tcx = fx.tcx;
    let mut slots: Vec<Option<Slot>> = vec![None; body.local_decls.len()];
    let mut buffer = None;
    let mut values = Vec::new();
    let mut result = None;
    let mut frozen = false;
    let mut block = mir::START_BLOCK;
    for _ in 0..body.basic_blocks.len() {
        let data = &body.basic_blocks[block];
        for stmt in &data.statements {
            let StatementKind::Assign(a) = &stmt.kind else {
                if matches!(stmt.kind, StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop) {
                    continue;
                }
                return None;
            };
            let (dst, rhs) = &**a;
            if *dst == Place::from(mir::RETURN_PLACE) && matches!(rhs, Rvalue::Use(Operand::Constant(_), _)) {
                continue;
            }
            if result.is_some() { return None; }
            let scope = outer(body, stmt.source_info.scope);
            let index = |p: Place<'tcx>| match &p.projection[..] {
                [PlaceElem::Index(local)] => slots[local.index()]?.index(),
                [PlaceElem::ConstantIndex { offset, from_end: false, .. }] => usize::try_from(*offset).ok(),
                _ => None,
            };
            let mut load = |op: &Operand<'tcx>| -> Option<Slot> {
                if let Some(p) = op.place() {
                    if p.local.index() == 1 { return Some(Float(*inputs.get(element(p, &slots)?)?)); }
                    if Some(p.local) == buffer { return Some(Float(*values.get(index(p)?)?)); }
                } else if op.ty(body, tcx) == ty && op.constant().is_some() {
                    return Some(Float(ScalarValue(codegen_operand(fx, op).load_scalar(fx), None)));
                }
                get(fx, body, &slots, op)
            };
            let value = match rhs {
                Rvalue::Repeat(op, n) if op.ty(body, tcx) == ty && op.constant().is_some() && buffer.is_none() => {
                    let n = n.try_to_target_usize(tcx)? as usize;
                    if !(1..=128).contains(&n) { return None; }
                    values = vec![load(op)?.float()?; n];
                    buffer = Some(dst.as_local()?);
                    continue;
                }
                Rvalue::Use(op, _) => load(op)?,
                Rvalue::Ref(_, mir::BorrowKind::Shared, p) if p.as_local() == buffer && buffer.is_some() => {
                    frozen = true;
                    Slice
                }
                Rvalue::Cast(CastKind::PointerCoercion(PointerCoercion::Unsize, _), op, _)
                    if matches!(load(op)?, Slice) => Slice,
                Rvalue::RawPtr(_, p) if matches!(&p.projection[..], [PlaceElem::Deref])
                    && matches!(slots[p.local.index()], Some(Slice)) && core(tcx, scope?, "iter") => Ptr,
                Rvalue::Cast(CastKind::Transmute | CastKind::PtrToPtr, op, _) if core(tcx, scope?, "iter") =>
                    load(op)?,
                Rvalue::BinaryOp(BinOp::Offset, pair) if core(tcx, scope?, "iter")
                    && matches!(load(&pair.0)?, Ptr) && load(&pair.1)?.index()? == values.len() => End,
                Rvalue::Aggregate(kind, fields) if matches!(&**kind, mir::AggregateKind::Adt(..))
                    && fields.len() == 3 && core(tcx, scope?, "iter")
                    && matches!(load(&fields[FieldIdx::from_usize(0)])?, Ptr)
                    && matches!(load(&fields[FieldIdx::from_usize(1)])?, End) => Iter(1),
                Rvalue::BinaryOp(BinOp::Lt, pair) => Index(usize::from(
                    load(&pair.0)?.index()? < load(&pair.1)?.index()?)),
                Rvalue::BinaryOp(op, pair) => {
                    let x = load(&pair.0)?.float()?;
                    let y = load(&pair.1)?.float()?;
                    Float(binary(fx, graph, *op, x, y)?)
                }
                _ => return None,
            };
            if Some(dst.local) == buffer && !frozen {
                *values.get_mut(index(*dst)?)? = value.float()?;
            } else if dst.local.index() == 2 && matches!(&dst.projection[..], [PlaceElem::Deref]) {
                result = Some(value.float()?);
            } else if dst.local.index() > 2 {
                slots[dst.as_local()?.index()] = Some(value);
            } else { return None; }
        }
        let term = data.terminator();
        block = match &term.kind {
            TerminatorKind::Return => return result,
            TerminatorKind::Call { func, args, destination, target: Some(next), .. } if result.is_none() => {
                let (id, _) = func.const_fn_def()?;
                let arg = get(fx, body, &slots, &args.first()?.node)?;
                let value = match arg {
                    Slice if args.len() == 1 && core(tcx, id, "iter") => Iter(1),
                    Iter(1) if (args.len() == 1 && iterator(tcx, id, "sum"))
                        || (args.len() == 3 && iterator(tcx, id, "fold")
                            && iterator(tcx, outer(body, term.source_info.scope)?, "sum")) => {
                        let zero = if ty == tcx.types.f32 {
                            fx.bcx.ins().f32const(-0.0)
                        } else { fx.bcx.ins().f64const(-0.0) };
                        let mut sum = ScalarValue(zero, None);
                        for &x in &values { sum = binary(fx, graph, BinOp::Add, sum, x)?; }
                        Float(sum)
                    }
                    Float(x) if args.len() == 2 && args[0].node.ty(body, tcx) == ty => Float(power_call(fx, graph, ty, body, id, x, &args[1].node)?),
                    _ => return None,
                };
                let dst = destination.as_local()?;
                if dst.index() <= 2 { return None; }
                slots[dst.index()] = Some(value);
                *next
            }
            term => checked_target(fx, body, &slots, term)?,
        };
    }
    None
}
