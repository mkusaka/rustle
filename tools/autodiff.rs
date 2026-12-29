//! Width-one forward differentiation for local, straight-line float MIR.
use crate::prelude::*;
use rustc_ast::expand::autodiff_attrs::DiffActivity;
use rustc_attr_ir::find_attr;
use rustc_middle::mir::interpret::{GlobalAlloc, Scalar as InterpScalar};
use rustc_middle::ty::adjustment::PointerCoercion;

// The macro casts the primal function item to a function pointer. MIR may
// fold that cast to a pointer constant. Never guess a dynamic target.
fn primal<'tcx>(fx: &FunctionCx<'_, '_, 'tcx>, source: &Operand<'tcx>) -> Option<DefId> {
    if let Some(c) = source.constant() {
        let (value, _) = crate::constant::eval_mir_constant(fx, c);
        let ConstValue::Scalar(InterpScalar::Ptr(ptr, _)) = value else { return None };
        let (prov, offset) = ptr.prov_and_relative_offset();
        let GlobalAlloc::Function { instance, .. } = fx.tcx.global_alloc(prov.alloc_id()) else {
            return None;
        };
        return (offset.bytes() == 0).then(|| instance.def_id());
    }
    let place = source.place()?;
    if !place.projection.is_empty() || place.local.index() <= fx.mir.arg_count {
        return None;
    }
    let mut result = None;
    for block in fx.mir.basic_blocks.iter() {
        for stmt in &block.statements {
            let StatementKind::Assign(assign) = &stmt.kind else { continue };
            if assign.0.local != place.local {
                continue;
            }
            let id = match &assign.1 {
                Rvalue::Cast(CastKind::PointerCoercion(PointerCoercion::ReifyFnPointer(_), _),
                             operand, _) => {
                    let ty = fx.monomorphize(operand.ty(fx.mir, fx.tcx));
                    let ty::FnDef(id, _) = *ty.kind() else { return None };
                    id
                }
                Rvalue::Use(x, _) if x.constant().is_some() => primal(fx, x)?,
                _ => return None,
            };
            if result.replace(id).is_some() {
                return None;
            }
        }
    }
    result
}

// A structurally inactive value has no tangent. Omitting that term avoids
// introducing 0 * infinity when differentiating an active expression.
#[derive(Clone, Copy)]
struct Dual(Value, Option<Value>);

fn combine(
    fx: &mut FunctionCx<'_, '_, '_>, a: Option<Value>, b: Option<Value>, subtract: bool,
) -> Option<Value> {
    match (a, b) {
        (Some(x), Some(y)) if subtract => Some(fx.bcx.ins().fsub(x, y)),
        (Some(x), Some(y)) => Some(fx.bcx.ins().fadd(x, y)),
        (None, Some(y)) if subtract => Some(fx.bcx.ins().fneg(y)),
        _ => a.or(b),
    }
}

fn binary(fx: &mut FunctionCx<'_, '_, '_>, op: BinOp, a: Dual, b: Dual) -> Option<Dual> {
    Some(match op {
        BinOp::Add => Dual(fx.bcx.ins().fadd(a.0, b.0), combine(fx, a.1, b.1, false)),
        BinOp::Sub => Dual(fx.bcx.ins().fsub(a.0, b.0), combine(fx, a.1, b.1, true)),
        BinOp::Mul => {
            let dx = a.1.map(|v| fx.bcx.ins().fmul(v, b.0));
            let dy = b.1.map(|v| fx.bcx.ins().fmul(a.0, v));
            Dual(fx.bcx.ins().fmul(a.0, b.0), combine(fx, dx, dy, false))
        }
        BinOp::Div => {
            let q = fx.bcx.ins().fdiv(a.0, b.0);
            let dy = b.1.map(|v| fx.bcx.ins().fmul(q, v));
            let dq = combine(fx, a.1, dy, true).map(|v| fx.bcx.ins().fdiv(v, b.0));
            Dual(q, dq)
        }
        _ => return None,
    })
}

fn read<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, locals: &[Option<Dual>], op: &Operand<'tcx>, ty: Ty<'tcx>,
) -> Option<Dual> {
    if let Some(p) = op.place() {
        if !p.projection.is_empty() {
            return None;
        }
        return locals[p.local.index()];
    }
    if op.constant()?.const_.ty() != ty {
        return None;
    }
    Some(Dual(codegen_operand(fx, op).load_scalar(fx), None))
}

pub(super) fn forward<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    source: &Operand<'tcx>,
    derivative: &Operand<'tcx>,
    tuple: CValue<'tcx>,
    ret: CPlace<'tcx>,
    span: Span,
) {
    let tcx = fx.tcx;
    let fail = |why: &str| -> ! {
        tcx.dcx().span_fatal(span, format!("unsupported Rustle autodiff: {why}"))
    };
    let diff_ty = fx.monomorphize(derivative.ty(fx.mir, tcx));
    let ty::FnDef(diff, _) = *diff_ty.kind() else { fail("expected a derivative function") };
    let Some(Some(attrs)) = find_attr!(tcx, diff, RustcAutodiff(attr) => attr.clone()) else {
        fail("expected an autodiff_forward wrapper")
    };
    if !attrs.mode.is_fwd() || attrs.width != 1
        || !matches!(attrs.ret_activity, DiffActivity::Dual | DiffActivity::DualOnly)
        || !attrs.input_activity.iter().all(|a| matches!(a, DiffActivity::Dual | DiffActivity::Const))
    {
        fail("expected width-one forward mode, Dual or Const inputs and a Dual or DualOnly result");
    }
    let Some(def) = primal(fx, source) else { fail("expected a known primal function") };
    if !def.is_local() || !matches!(tcx.def_kind(def), rustc_hir::def::DefKind::Fn)
        || tcx.generics_of(def).count() != 0 || !tcx.is_mir_available(def)
    {
        fail("expected a local non-generic function");
    }
    let body = tcx.optimized_mir(def);
    let ty = body.local_decls[mir::RETURN_PLACE].ty;
    if (ty != tcx.types.f32 && ty != tcx.types.f64)
        || body.arg_count != attrs.input_activity.len()
        || body.args_iter().any(|arg| body.local_decls[arg].ty != ty)
    {
        fail("expected matching scalar f32 or f64 inputs and result");
    }
    let pair = attrs.ret_activity == DiffActivity::Dual;
    let result_ty = ret.layout().ty;
    if pair {
        if !matches!(result_ty.kind(), ty::Tuple(fields)
            if fields.len() == 2 && fields[0] == ty && fields[1] == ty)
        {
            fail("expected a primal and tangent result pair");
        }
    } else if result_ty != ty {
        fail("expected a scalar tangent result");
    }
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { fail("expected an argument tuple") };
    let count = body.arg_count + attrs.input_activity.iter()
        .filter(|a| matches!(a, DiffActivity::Dual)).count();
    if fields.len() != count || (0..fields.len()).any(|i| fields[i] != ty) {
        fail("argument tuple does not match derivative activities");
    }
    if body.basic_blocks.len() != 1
        || !matches!(body.basic_blocks[mir::START_BLOCK].terminator().kind, TerminatorKind::Return)
    {
        fail("expected straight-line arithmetic without control flow or calls");
    }
    let mut locals = vec![None; body.local_decls.len()];
    let (ptr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(ptr, tuple.layout());
    let mut index = 0;
    let mut next = || {
        let field = tuple.value_field(fx, FieldIdx::from_usize(index));
        index += 1;
        field.load_scalar(fx)
    };
    for (arg, activity) in body.args_iter().zip(attrs.input_activity.iter()) {
        let x = next();
        let dx = if *activity == DiffActivity::Dual { Some(next()) } else { None };
        locals[arg.index()] = Some(Dual(x, dx));
    }
    for stmt in &body.basic_blocks[mir::START_BLOCK].statements {
        let assign = match &stmt.kind {
            StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop => continue,
            StatementKind::Assign(assign) => assign,
            _ => fail("unsupported primal statement"),
        };
        let (dst, rhs) = &**assign;
        if !dst.projection.is_empty() || body.local_decls[dst.local].ty != ty {
            fail("expected a scalar float local");
        }
        let mut load = |op: &Operand<'tcx>| read(fx, &locals, op, ty)
            .unwrap_or_else(|| fail("unsupported primal operand"));
        let value = match rhs {
            Rvalue::Use(x, _) => load(x),
            Rvalue::UnaryOp(UnOp::Neg, x) => {
                let x = load(x);
                Dual(fx.bcx.ins().fneg(x.0), x.1.map(|v| fx.bcx.ins().fneg(v)))
            }
            Rvalue::BinaryOp(op, operands) => {
                let a = load(&operands.0);
                let b = load(&operands.1);
                binary(fx, *op, a, b).unwrap_or_else(|| fail("unsupported arithmetic operation"))
            }
            _ => fail("unsupported primal expression"),
        };
        locals[dst.local.index()] = Some(value);
    }
    let Dual(value, tangent) = locals[0].unwrap_or_else(|| fail("missing return value"));
    let tangent = tangent.unwrap_or_else(|| {
        let bits = if ty == tcx.types.f32 { types::I32 } else { types::I64 };
        let zero = fx.bcx.ins().iconst(bits, 0);
        codegen_bitcast(fx, if ty == tcx.types.f32 { types::F32 } else { types::F64 }, zero)
    });
    if pair {
        let primal = ret.place_field(fx, FieldIdx::from_usize(0));
        primal.write_cvalue(fx, CValue::by_val(value, primal.layout()));
        let shadow = ret.place_field(fx, FieldIdx::from_usize(1));
        shadow.write_cvalue(fx, CValue::by_val(tangent, shadow.layout()));
    } else {
        ret.write_cvalue(fx, CValue::by_val(tangent, ret.layout()));
    }
}
