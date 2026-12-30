//! Inactive integer controls and loop counters, with Rust's own checked arithmetic ABI.
use super::*;

pub(super) fn integer(ty: Ty<'_>) -> bool {
    match ty.kind() {
        ty::Int(i) => *i != IntTy::I128,
        ty::Uint(i) => *i != UintTy::U128,
        _ => false,
    }
}

// In acyclic bodies the two fields of a checked arithmetic result share
// a local index in the scalar and predicate frames respectively.
pub(super) fn checked_field<'tcx>(
    tcx: TyCtxt<'tcx>, body: &Body<'tcx>, p: Place<'tcx>, field: usize,
) -> bool {
    matches!(p.projection.as_ref(), [PlaceElem::Field(index, _)] if index.index() == field)
        && matches!(body.local_decls[p.local].ty.kind(), ty::Tuple(fields)
            if fields.len() == 2 && integer(fields[0]) && fields[1] == tcx.types.bool)
}

pub(super) fn places<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    body: &Body<'tcx>,
    inputs: &[ScalarValue],
) -> Vec<Option<CPlace<'tcx>>> {
    let mut slots = vec![None; body.local_decls.len()];
    for (local, decl) in body.local_decls.iter_enumerated() {
        if integer(decl.ty) {
            let layout = fx.layout_of(decl.ty);
            let slot = CPlace::new_var(fx, local, layout);
            if let Some(x) = local.index().checked_sub(1).and_then(|i| inputs.get(i)) {
                slot.write_cvalue(fx, CValue::by_val(x.0, layout));
            }
            slots[local.index()] = Some(slot);
        } else if matches!(decl.ty.kind(), ty::Tuple(fields)
            if fields.len() == 2 && integer(fields[0]) && fields[1] == fx.tcx.types.bool)
        {
            // Checked arithmetic produces a pair, whose fields are read by
            // the Assert and by its success block respectively.
            let layout = fx.layout_of(decl.ty);
            slots[local.index()] = Some(CPlace::new_stack_slot(fx, layout));
        }
    }
    slots
}

pub(super) fn operand<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    slots: &[Option<CPlace<'tcx>>],
    op: &Operand<'tcx>,
) -> Option<CValue<'tcx>> {
    if let Some(c) = op.constant() {
        return integer(c.const_.ty()).then(|| codegen_operand(fx, op));
    }
    let p = op.place()?;
    let mut slot = (*slots.get(p.local.index())?)?;
    if !p.projection.is_empty() {
        if p.projection.len() != 1 || !matches!(slot.layout().ty.kind(), ty::Tuple(_)) {
            return None;
        }
        let PlaceElem::Field(field, _) = p.projection[0] else { return None };
        slot = slot.place_field(fx, field);
    }
    Some(slot.to_cvalue(fx))
}

pub(super) fn cast<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, x: Value, src: Ty<'tcx>, dst: Ty<'tcx>,
) -> Value {
    let to = fx.clif_type(dst).unwrap();
    crate::cast::clif_intcast(fx, x, to, matches!(src.kind(), ty::Int(_)))
}

pub(super) fn assign<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    body: &Body<'tcx>,
    slots: &[Option<CPlace<'tcx>>],
    predicates: &mut [Option<Value>],
    dst: Local,
    rhs: &Rvalue<'tcx>,
    span: Span,
) -> bool {
    let tcx = fx.tcx;
    let bad = || -> ! {
        tcx.dcx().span_fatal(span, "unsupported Rustle autodiff: unsupported integer counter operation")
    };
    let slot = slots[dst.index()];
    if slot.is_none() && body.local_decls[dst].ty != tcx.types.bool {
        return false;
    }
    let result = match rhs {
        Rvalue::Use(op, _) => {
            let Some(value) = operand(fx, slots, op) else { return false };
            value
        }
        Rvalue::Cast(CastKind::IntToInt, op, dst_ty)
            if integer(op.ty(body, tcx)) && integer(*dst_ty) => {
            let value = operand(fx, slots, op).unwrap_or_else(|| bad()).load_scalar(fx);
            let result = cast(fx, value, op.ty(body, tcx), *dst_ty);
            CValue::by_val(result, fx.layout_of(*dst_ty))
        }
        Rvalue::UnaryOp(UnOp::Neg, op) if integer(op.ty(body, tcx)) => {
            let value = operand(fx, slots, op).unwrap_or_else(|| bad()).load_scalar(fx);
            CValue::by_val(fx.bcx.ins().ineg(value), fx.layout_of(op.ty(body, tcx)))
        }
        Rvalue::UnaryOp(UnOp::Not, op) if integer(op.ty(body, tcx)) => {
            let value = operand(fx, slots, op).unwrap_or_else(|| bad()).load_scalar(fx);
            CValue::by_val(fx.bcx.ins().bnot(value), fx.layout_of(op.ty(body, tcx)))
        }
        Rvalue::BinaryOp(op, pair) if integer(pair.0.ty(body, tcx)) => {
            let lhs = operand(fx, slots, &pair.0).unwrap_or_else(|| bad());
            let rhs = operand(fx, slots, &pair.1).unwrap_or_else(|| bad());
            if let Some(wrapping) = op.overflowing_to_wrapping() {
                if !matches!(wrapping, BinOp::Add | BinOp::Sub | BinOp::Mul) {
                    bad();
                }
                crate::num::codegen_checked_int_binop(fx, wrapping, lhs, rhs)
            } else {
                match op {
                    BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Rem
                    | BinOp::BitAnd | BinOp::BitOr | BinOp::BitXor
                    | BinOp::Shl | BinOp::Shr | BinOp::ShlUnchecked | BinOp::ShrUnchecked
                    | BinOp::AddUnchecked | BinOp::SubUnchecked | BinOp::MulUnchecked
                    | BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge =>
                        crate::num::codegen_binop(fx, *op, lhs, rhs),
                    _ => bad(),
                }
            }
        }
        _ if slot.is_some() => bad(),
        _ => return false,
    };
    if let Some(slot) = slot {
        slot.write_cvalue(fx, result);
    } else {
        predicates[dst.index()] = Some(result.load_scalar(fx));
    }
    true
}

pub(super) fn integer_assertion(msg: &mir::AssertMessage<'_>) -> bool {
    matches!(msg, AssertKind::Overflow(
        BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Rem | BinOp::Shl | BinOp::Shr, ..
    ) | AssertKind::OverflowNeg(_) | AssertKind::DivisionByZero(_) | AssertKind::RemainderByZero(_))
}

pub(super) fn assert_update<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    body: &Body<'tcx>,
    slots: &[Option<CPlace<'tcx>>],
    predicates: &[Option<Value>],
    term: &Terminator<'tcx>,
    success: Block,
    pending: Option<(CPlace<'tcx>, Value)>,
) {
    let TerminatorKind::Assert { cond, expected, msg, unwind, .. } = &term.kind else {
        unreachable!()
    };
    let span = term.source_info.span;
    let tcx = fx.tcx;
    if !integer_assertion(msg) || matches!(unwind, UnwindAction::Cleanup(_))
    {
        tcx.dcx().span_fatal(span, "unsupported Rustle autodiff: unsupported integer assertion");
    }
    // Division by zero and signed MIN / -1 (including remainder)
    // are mandatory panics, even with -Coverflow-checks=no.
    if !tcx.sess.overflow_checks() && msg.is_optional_overflow_check() {
        fx.bcx.ins().jump(success, &[]);
        return;
    }
    let flag = if cond.constant().is_some() && cond.ty(body, tcx) == tcx.types.bool {
        codegen_operand(fx, cond).load_scalar(fx)
    } else if let Some(value) = operand(fx, slots, cond) {
        value.load_scalar(fx)
    } else if let Some(p) = cond.place()
        && (p.projection.is_empty() || (slots.is_empty() && checked_field(tcx, body, p, 1)))
        && let Some(value) = predicates[p.local.index()]
    {
        value
    } else {
        tcx.dcx().span_fatal(span, "unsupported Rustle autodiff: expected overflow flag")
    };
    let failure = fx.bcx.create_block();
    let (yes, no) = if *expected { (success, failure) } else { (failure, success) };
    fx.bcx.ins().brif(flag, yes, &[], no, &[]);
    fx.bcx.switch_to_block(failure);
    if let Some((place, value)) = pending {
        place.write_cvalue(fx, CValue::by_val(value, place.layout()));
    }
    // The primal's source scope indices are not valid in the wrapper.
    let location = fx.get_caller_location(SourceInfo::outermost(span)).load_scalar(fx);
    crate::base::codegen_panic_inner(fx, msg.panic_function(), &[location], *unwind, span);
}
