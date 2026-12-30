//! Unroll statically determined Range<usize> loops over one fixed array.
//! Only indices and loop conditions are evaluated here. Float operations
//! use the same runtime values and derivative graph as acyclic MIR.
use super::*;

#[derive(Clone, Copy)]
enum Cell {
    Number(ScalarValue),
    Index(u64),
    Range(u64, u64),
    Iterator(mir::Local),
    Item(Option<u64>),
}

impl Cell {
    fn index(self) -> Option<u64> {
        if let Self::Index(i) = self { Some(i) } else { None }
    }

    fn number(self) -> Option<ScalarValue> {
        if let Self::Number(x) = self { Some(x) } else { None }
    }
}

// Some optimization levels fold the range constructor to a constant
// before inlining Iterator::next. Read fields using target layout and
// endianness, including non-zero offsets within promoted allocations.
fn constant_range<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, operand: &Operand<'tcx>,
) -> Option<Cell> {
    use rustc_middle::mir::interpret::alloc_range;
    let tcx = fx.tcx;
    let (value, ty) = crate::constant::eval_mir_constant(fx, operand.constant()?);
    let ty::Adt(def, args) = *ty.kind() else { return None };
    if Some(def.did()) != tcx.lang_items().range_struct() || args.type_at(0) != tcx.types.usize {
        return None;
    }
    let ConstValue::Indirect { alloc_id, offset } = value else { return None };
    let GlobalAlloc::Memory(alloc) = tcx.global_alloc(alloc_id) else { return None };
    let layout = fx.layout_of(ty);
    let size = fx.layout_of(tcx.types.usize).size;
    let field = |i| {
        let range = alloc_range(offset + layout.fields.offset(i), size);
        let scalar = alloc.inner().read_scalar(&tcx, range, false).ok()?;
        ConstValue::Scalar(scalar).try_to_target_usize(tcx)
    };
    Some(Cell::Range(field(0)?, field(1)?))
}

pub(super) fn evaluate_array<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    body: &Body<'tcx>,
    ty: Ty<'tcx>,
    dims: &[u64],
    values: &[ScalarValue],
    graph: &mut Graph,
) -> Option<ScalarValue> {
    use Cell::*;
    let tcx = fx.tcx;
    let lang = tcx.lang_items();
    let mut cells = vec![None; body.local_decls.len()];
    let mut block = mir::START_BLOCK;
    // Limit work even for empty, infinite or enormous user-written loops.
    let mut fuel = 16384usize;
    loop {
        let data = &body.basic_blocks[block];
        fuel = fuel.checked_sub(data.statements.len() + 1)?;
        for stmt in &data.statements {
            let (dst, rhs) = match &stmt.kind {
                StatementKind::StorageLive(l) | StatementKind::StorageDead(l) => {
                    cells[l.index()] = None;
                    continue;
                }
                StatementKind::ConstEvalCounter | StatementKind::Nop => continue,
                StatementKind::Assign(a) => &**a,
                _ => return None,
            };
            let dst = dst.as_local()?;
            let mut load = |op: &Operand<'tcx>| -> Option<Cell> {
                if let Some(p) = op.place() {
                    if p.projection.is_empty() {
                        return cells[p.local.index()];
                    }
                    if let [PlaceElem::Downcast(_, variant), PlaceElem::Field(field, _)] = &p.projection[..]
                        && variant.index() == 1 && field.index() == 0
                        && let Item(Some(i)) = cells[p.local.index()]?
                    {
                        return Some(Index(i));
                    }
                    if p.local.index() != 1 || op.ty(body, tcx) != ty
                        || p.projection.len() != dims.len() + 1 || !matches!(p.projection[0], PlaceElem::Deref)
                    {
                        return None;
                    }
                    let mut offset = 0;
                    for (step, &dim) in p.projection[1..].iter().zip(dims) {
                        let i = match *step {
                            PlaceElem::Index(l) => cells[l.index()]?.index()?,
                            PlaceElem::ConstantIndex { offset, from_end: false, .. } => offset,
                            _ => return None,
                        };
                        if i >= dim { return None; }
                        offset = offset * dim + i;
                    }
                    return Some(Number(*values.get(offset as usize)?));
                }
                op.constant()?;
                if op.ty(body, tcx) == ty {
                    Some(Number(ScalarValue(codegen_operand(fx, op).load_scalar(fx), None)))
                } else {
                    Some(Index(index_value(fx, body, op)?))
                }
            };
            let value = match rhs {
                Rvalue::Use(op, _) => load(op)?,
                Rvalue::Aggregate(kind, ops) => {
                    let mir::AggregateKind::Adt(id, variant, args, ..) = &**kind else { return None };
                    if Some(*id) == lang.range_struct() && args.type_at(0) == tcx.types.usize && ops.len() == 2 {
                        Range(load(&ops[FieldIdx::from_usize(0)])?.index()?,
                              load(&ops[FieldIdx::from_usize(1)])?.index()?)
                    } else if Some(*id) == lang.option_type() && args.type_at(0) == tcx.types.usize
                        && variant.index() == 1 && ops.len() == 1
                    {
                        Item(Some(load(&ops[FieldIdx::from_usize(0)])?.index()?))
                    } else {
                        return None;
                    }
                }
                Rvalue::Ref(_, mir::BorrowKind::Mut { .. }, p)
                    if matches!(cells[p.as_local()?.index()]?, Range(..)) => Iterator(p.local),
                Rvalue::Discriminant(p) => {
                    let Item(i) = cells[p.as_local()?.index()]? else { return None };
                    Index(u64::from(i.is_some()))
                }
                Rvalue::BinaryOp(op, operands) => {
                    let a = load(&operands.0)?;
                    let b = load(&operands.1)?;
                    match (op, a, b) {
                        (BinOp::Lt, Index(i), Index(j)) => Index(u64::from(i < j)),
                        (BinOp::AddUnchecked, Index(i), Index(j)) => Index(i.checked_add(j)?),
                        (_, Number(x), Number(y)) => Number(binary(fx, graph, *op, x, y)?),
                        _ => return None,
                    }
                }
                _ => return None,
            };
            cells[dst.index()] = Some(value);
        }
        block = match &data.terminator().kind {
            TerminatorKind::Return => return cells[mir::RETURN_PLACE.index()]?.number(),
            TerminatorKind::Goto { target, .. } => *target,
            TerminatorKind::Call { func, args, destination, target: Some(next), .. } if args.len() == 1 => {
                let (id, _) = func.const_fn_def()?;
                let arg = &args[0].node;
                let src = if let Some(p) = arg.place() {
                    cells[p.as_local()?.index()]?
                } else {
                    constant_range(fx, arg)?
                };
                let result = if Some(id) == lang.into_iter_fn() && matches!(src, Range(..)) {
                    src
                } else if Some(id) == lang.next_fn() && let Iterator(iter) = src {
                    let Range(i, end) = cells[iter.index()]? else { return None };
                    if i < end {
                        cells[iter.index()] = Some(Range(i + 1, end));
                        Item(Some(i))
                    } else {
                        Item(None)
                    }
                } else {
                    return None;
                };
                cells[destination.as_local()?.index()] = Some(result);
                *next
            }
            TerminatorKind::SwitchInt { discr, targets } => {
                let i = cells[discr.place()?.as_local()?.index()]?.index()?;
                targets.target_for_value(i.into())
            }
            TerminatorKind::Assert { cond, expected, msg, target, .. }
                if matches!(&**msg, AssertKind::BoundsCheck { .. })
                    && cells[cond.place()?.as_local()?.index()]?.index()? == u64::from(*expected) => *target,
            _ => return None,
        };
    }
}
