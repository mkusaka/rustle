//! Fuse only a complete linear Box<u8> allocation, read and drop. The
//! pointer cannot escape, its address cannot be observed and the allocator
//! cannot be replaced by the program. Reject all other ownership patterns.
extern crate rustc_ast;

use super::*;
use rustc_ast::expand::allocator::AllocatorKind;
use rustc_middle::mir::{
    AssertKind, BasicBlockData, CastKind, Local, ProjectionElem, RETURN_PLACE, START_BLOCK,
};
use rustc_span::sym;

fn assignments<'a, 'tcx>(
    block: &'a BasicBlockData<'tcx>,
) -> Option<Vec<&'a (Place<'tcx>, Rvalue<'tcx>)>> {
    let mut items = vec![];
    for s in &block.statements {
        match &s.kind {
            StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop => {}
            StatementKind::Assign(a) => items.push(&**a),
            _ => return None,
        }
    }
    Some(items)
}

fn local(op: &Operand<'_>) -> Option<Local> {
    match op {
        Operand::Copy(p) | Operand::Move(p) => p.as_local(),
        _ => None,
    }
}

impl<'tcx> Function<'_, 'tcx> {
    pub(super) fn boxed(&mut self) -> Option<String> {
        let body = self.body;
        let blocks = &body.basic_blocks;
        let start = &blocks[START_BLOCK];
        let TerminatorKind::Call {
            func,
            args,
            destination,
            target: Some(next),
            unwind: UnwindAction::Unreachable,
            ..
        } = &start.terminator().kind
        else {
            return None;
        };
        let tcx = self.graph.tcx;
        let (id, _) = func.const_fn_def()?;
        if !tcx.is_diagnostic_item(sym::box_new, id) {
            return None;
        }
        if tcx.allocator_kind(()) != Some(AllocatorKind::Default) {
            self.unsupported("Box with a custom or missing allocator");
        }
        let owner = destination.as_local()?;
        let ty = body.local_decls[owner].ty;
        if !ty.is_box_global(tcx)
            || ty.boxed_ty()? != tcx.types.u8
            || body.return_ty() != tcx.types.u8
            || !assignments(start)?.is_empty()
            || body
                .args_iter()
                .any(|i| body.local_decls[i].ty != tcx.types.u8)
        {
            return None;
        }

        let after = &blocks[*next];
        let setup = assignments(after)?;
        let (pointer, Rvalue::Cast(CastKind::BoxDerefTransmute, Operand::Copy(inner), _)) =
            setup.first()?
        else {
            return None;
        };
        let ptr = pointer.as_local()?;
        if owner != inner.local
            || !matches!(&inner.projection[..], [ProjectionElem::Field(i,_)] if i.as_usize()==0)
        {
            return None;
        }

        // Debug builds insert an explicit null check before the read. The
        // adapter always checks MapPages before touching the mapped byte.
        let (read, drop_block) = match &after.terminator().kind {
            TerminatorKind::Assert {
                cond,
                expected: true,
                msg,
                target,
                unwind: UnwindAction::Unreachable,
                ..
            } if matches!(**msg, AssertKind::NullPointerDereference) => {
                let [
                    _,
                    (addr, Rvalue::Cast(CastKind::Transmute, source, kind)),
                    (is_null, Rvalue::BinaryOp(BinOp::Eq, eq)),
                    (ok, Rvalue::UnaryOp(UnOp::Not, flag)),
                ] = setup.as_slice()
                else {
                    return None;
                };
                let Operand::Constant(zero) = &eq.1 else {
                    return None;
                };
                if local(source)? != ptr
                    || *kind != tcx.types.usize
                    || local(&eq.0)? != addr.as_local()?
                    || zero
                        .const_
                        .try_eval_bits(tcx, ty::TypingEnv::fully_monomorphized())?
                        != 0
                    || local(flag)? != is_null.as_local()?
                    || local(cond)? != ok.as_local()?
                {
                    return None;
                }
                let load = &blocks[*target];
                let [read] = *assignments(load)?.as_slice() else {
                    return None;
                };
                (read, load)
            }
            _ => {
                let [_, read] = *setup.as_slice() else {
                    return None;
                };
                (read, after)
            }
        };
        let (dst, Rvalue::Use(Operand::Copy(src), _)) = read else {
            return None;
        };
        if dst.as_local()? != RETURN_PLACE
            || src.local != ptr
            || !matches!(&src.projection[..], [ProjectionElem::Deref])
        {
            return None;
        }
        let TerminatorKind::Drop {
            place,
            target,
            unwind: UnwindAction::Unreachable,
            ..
        } = &drop_block.terminator().kind
        else {
            return None;
        };
        let end = &blocks[*target];
        if place.as_local()? != owner
            || !assignments(end)?.is_empty()
            || !matches!(end.terminator().kind, TerminatorKind::Return)
        {
            return None;
        }
        let [arg] = &args[..] else { return None };
        let mut block = vec![];
        let src = match &arg.node {
            Operand::Constant(v) => {
                let bits = v
                    .const_
                    .try_eval_bits(tcx, ty::TypingEnv::fully_monomorphized())?;
                block.push(format!(r#"["const",0,{bits}]"#));
                0
            }
            op => {
                let i = local(op)?.as_usize();
                if !(1..=body.arg_count).contains(&i) {
                    return None;
                }
                i
            }
        };
        self.types = vec!["u8"; body.arg_count + 1];
        block.push(format!(r#"["box",0,{src}]"#));
        block.push(r#"["return",0]"#.to_owned());
        Some(format!(
            r#"{{"args":{},"locals":{:?},"blocks":[[{}]]}}"#,
            body.arg_count,
            self.types,
            block.join(",")
        ))
    }
}
