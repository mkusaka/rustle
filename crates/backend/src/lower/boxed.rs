//! Linear ownership of a scoped byte buffer. Translate one complete lifetime
//! into one block. MIR locals holding pointers are symbolic and never escape.
//! No pointer value or allocator-specific layout crosses into the scalar IR.
extern crate rustc_ast;

use super::*;
use rustc_ast::expand::allocator::AllocatorKind;
use rustc_middle::mir::{
    AggregateKind, AssertKind, BasicBlockData, BorrowKind, CastKind, Local, ProjectionElem,
    RETURN_PLACE, START_BLOCK,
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

#[derive(Clone, Copy, PartialEq, Eq)]
enum Value {
    Byte(usize),
    Pointer,
    Address,
    IsNull,
    NonNull,
    Buffer,
    Raw,
    Length(usize),
    Slice(usize),
    Bound(u128),
    At(usize),
}

struct Buffer<'a, 'tcx> {
    tcx: TyCtxt<'tcx>,
    body: &'a Body<'tcx>,
    values: Vec<Option<Value>>,
    code: Vec<String>,
    next: usize,
    capacity: usize,
}

impl<'tcx> Buffer<'_, 'tcx> {
    fn temp(&mut self) -> Option<usize> {
        let i = self.next;
        if i >= 65535 {
            return None;
        }
        self.next += 1;
        Some(i)
    }

    fn get(&self, op: &Operand<'_>) -> Option<Value> {
        self.values[local(op)?.as_usize()]
    }

    fn number(&self, op: &Operand<'tcx>) -> Option<u128> {
        let Operand::Constant(v) = op else {
            return None;
        };
        v.const_
            .try_eval_bits(self.tcx, ty::TypingEnv::fully_monomorphized())
    }

    fn index(&self, p: &Place<'tcx>) -> Option<usize> {
        if let Some(Value::At(offset)) = self.values[p.local.as_usize()] {
            return matches!(&p.projection[..], [ProjectionElem::Deref]).then_some(offset);
        }
        if self.values[p.local.as_usize()] != Some(Value::Pointer) {
            return None;
        }
        match &p.projection[..] {
            [ProjectionElem::Deref] if self.capacity == 1 => Some(0),
            [
                ProjectionElem::Deref,
                ProjectionElem::ConstantIndex {
                    offset,
                    from_end: false,
                    ..
                },
            ] if *offset < self.capacity as u64 => Some(*offset as usize),
            _ => None,
        }
    }

    fn byte(&mut self, op: &Operand<'tcx>) -> Option<usize> {
        if op.ty(&self.body.local_decls, self.tcx) != self.tcx.types.u8 {
            return None;
        }
        if let Some(Value::Byte(slot)) = self.get(op) {
            return Some(slot);
        }
        let dst = self.temp()?;
        match op {
            Operand::Constant(_) => {
                let n = self.number(op)?;
                self.code.push(format!(r#"["const",{dst},{n}]"#));
            }
            Operand::Copy(p) | Operand::Move(p) => {
                let offset = self.index(p)?;
                self.code.push(format!(r#"["load",{dst},{offset}]"#));
            }
            _ => return None,
        }
        Some(dst)
    }

    fn arithmetic(&mut self, r: &Rvalue<'tcx>) -> Option<usize> {
        let dst = match r {
            Rvalue::Use(x, _) => return self.byte(x),
            Rvalue::UnaryOp(UnOp::Not, x) => {
                let a = self.byte(x)?;
                let d = self.temp()?;
                self.code.push(format!(r#"["not",{d},{a}]"#));
                d
            }
            Rvalue::BinaryOp(op, pair) => {
                let name = match op {
                    BinOp::BitXor => "xor",
                    BinOp::BitOr => "or",
                    BinOp::BitAnd => "and",
                    BinOp::Add => "add",
                    BinOp::Sub => "sub",
                    _ => return None,
                };
                let a = self.byte(&pair.0)?;
                let b = self.byte(&pair.1)?;
                let d = self.temp()?;
                self.code.push(format!(r#"["{name}",{d},{a},{b}]"#));
                d
            }
            _ => return None,
        };
        Some(dst)
    }

    fn assign(&mut self, owner: Local, p: &Place<'tcx>, r: &Rvalue<'tcx>) -> Option<()> {
        let Some(l) = p.as_local() else {
            if matches!(self.values[p.local.as_usize()], Some(Value::At(_)))
                && !self.body.local_decls[p.local].ty.is_mutable_ptr()
            {
                return None;
            }
            let offset = self.index(p)?;
            if p.ty(&self.body.local_decls, self.tcx).ty != self.tcx.types.u8 {
                return None;
            }
            let src = self.arithmetic(r)?;
            self.code.push(format!(r#"["store",{src},{offset}]"#));
            return Some(());
        };
        if l == owner {
            return None;
        }
        let value = match r {
            Rvalue::Use(Operand::Copy(place), _)
                if place.local == owner
                    && matches!(&place.projection[..],[ProjectionElem::Field(i,_)] if i.as_usize()==1) =>
            {
                Value::Length(self.capacity)
            }
            Rvalue::Use(Operand::Copy(place), _)
                if place.local == owner
                    && place.projection.len() == 3
                    && place
                        .projection
                        .iter()
                        .all(|p| matches!(p,ProjectionElem::Field(i,_) if i.as_usize()==0)) =>
            {
                Value::Buffer
            }
            Rvalue::Cast(CastKind::Transmute, source, ty)
                if self.get(source) == Some(Value::Buffer)
                    && matches!(ty.kind(),ty::RawPtr(inner,_) if *inner==self.tcx.types.u8) =>
            {
                Value::Raw
            }
            Rvalue::Aggregate(kind, args)
                if matches!(**kind,AggregateKind::RawPtr(ty,_) if matches!(ty.kind(),ty::Slice(inner) if *inner==self.tcx.types.u8))
                    && self.get(&args.raw[0]) == Some(Value::Raw)
                    && self.get(&args.raw[1]) == Some(Value::Length(self.capacity)) =>
            {
                Value::Slice(self.capacity)
            }
            Rvalue::BinaryOp(BinOp::Lt, pair)
                if self.get(&pair.1) == Some(Value::Length(self.capacity)) =>
            {
                let index = self.number(&pair.0)?;
                if index >= self.capacity as u128 {
                    return None;
                }
                Value::Bound(index)
            }
            Rvalue::Ref(_, BorrowKind::Mut { .. }, p)
                if self.values[p.local.as_usize()] == Some(Value::Slice(self.capacity))
                    && matches!(&p.projection[..], [ProjectionElem::Deref]) =>
            {
                Value::Slice(self.capacity)
            }
            Rvalue::Ref(_, BorrowKind::Shared | BorrowKind::Mut { .. }, p)
                if self.values[p.local.as_usize()] == Some(Value::Slice(self.capacity)) =>
            {
                let [
                    ProjectionElem::Deref,
                    ProjectionElem::ConstantIndex {
                        offset,
                        from_end: false,
                        ..
                    },
                ] = &p.projection[..]
                else {
                    return None;
                };
                if *offset >= self.capacity as u64 {
                    return None;
                }
                Value::At(*offset as usize)
            }

            Rvalue::Cast(CastKind::BoxDerefTransmute, Operand::Copy(inner), _)
                if owner == inner.local
                    && matches!(&inner.projection[..],[ProjectionElem::Field(i,_)] if i.as_usize()==0) =>
            {
                Value::Pointer
            }
            // Debug rustc checks for null before dereferencing a Box. The
            // mapping path already traps before returning a null pointer.
            Rvalue::Cast(CastKind::Transmute, source, t)
                if *t == self.tcx.types.usize && self.get(source) == Some(Value::Pointer) =>
            {
                Value::Address
            }
            Rvalue::BinaryOp(BinOp::Eq, eq)
                if self.get(&eq.0) == Some(Value::Address) && self.number(&eq.1) == Some(0) =>
            {
                Value::IsNull
            }
            Rvalue::UnaryOp(UnOp::Not, flag) if self.get(flag) == Some(Value::IsNull) => {
                Value::NonNull
            }
            _ if self.body.local_decls[l].ty == self.tcx.types.u8 => {
                Value::Byte(self.arithmetic(r)?)
            }
            _ => return None,
        };
        self.values[l.as_usize()] = Some(value);
        Some(())
    }

    // The pinned compiler inlines Vec::new and push into a zero-length
    // aggregate followed by alloc's push_mut calls. Follow only direct pushes
    // on that owner. The returned mutable references must never be used.
    // Since capacity and addresses are unobservable, reserve the final number
    // of pushed bytes once. The adapter maps a single page for the lifetime.
    fn vector(&mut self) -> Option<()> {
        let mut next = START_BLOCK;
        let mut owner = None;
        for _ in 0..self.body.basic_blocks.len() {
            let block = &self.body.basic_blocks[next];
            if !matches!(block.terminator().kind, TerminatorKind::Call { .. }) {
                self.code[0] = format!(r#"["alloc",{}]"#, self.capacity);
                return self.finish(owner?, next);
            }
            let TerminatorKind::Call {
                func,
                args,
                target: Some(target),
                destination,
                unwind: UnwindAction::Unreachable,
                ..
            } = &block.terminator().kind
            else {
                return None;
            };
            let (id, _) = func.const_fn_def()?;
            if self.tcx.get_diagnostic_item(sym::Vec)?.krate != id.krate
                || self.tcx.def_kind(id) != DefKind::AssocFn
                || self.tcx.opt_item_name(id)?.as_str() != "push_mut"
            {
                return None;
            }
            let setup = assignments(block)?;
            let mut it = setup.into_iter();
            if owner.is_none() {
                let (dst, Rvalue::Aggregate(kind, fields)) = it.next()? else {
                    return None;
                };
                let AggregateKind::Adt(def, _, types, ..) = **kind else {
                    return None;
                };
                if !self.tcx.is_diagnostic_item(sym::Vec, def)
                    || types.type_at(0) != self.tcx.types.u8
                    || self.tcx.lang_items().global_alloc_ty()?
                        != types.type_at(1).ty_adt_def()?.did()
                    || fields.len() != 2
                    || !matches!(fields.raw[0], Operand::Constant(_))
                    || self.number(&fields.raw[1]) != Some(0)
                    || self.tcx.allocator_kind(()) != Some(AllocatorKind::Default)
                {
                    return None;
                }
                owner = Some(dst.as_local()?);
                self.code.push(String::new());
            }
            let (dst, Rvalue::Ref(_, BorrowKind::Mut { .. }, source)) = it.next()? else {
                return None;
            };
            let [this, value] = &args[..] else {
                return None;
            };
            if source.as_local() != owner
                || dst.as_local()? != local(&this.node)?
                || it.next().is_some()
                || self.capacity >= 4096
            {
                return None;
            }
            let slot = self.byte(&value.node)?;
            self.code
                .push(format!(r#"["store",{slot},{}]"#, self.capacity));
            self.capacity += 1;
            self.values[destination.as_local()?.as_usize()] = None;
            next = *target;
        }
        None
    }

    // Each assignment produces a fresh slot. Reassigning the original MIR
    // local therefore cannot modify a previously copied value.
    fn finish(&mut self, owner: Local, mut next: rustc_middle::mir::BasicBlock) -> Option<()> {
        let blocks = &self.body.basic_blocks;
        for _ in 0..blocks.len() {
            let block = &blocks[next];
            for (p, r) in assignments(block)? {
                self.assign(owner, p, r)?;
            }
            next = match &block.terminator().kind {
                TerminatorKind::Assert {
                    cond,
                    expected: true,
                    msg,
                    target,
                    unwind: UnwindAction::Unreachable,
                    ..
                } if matches!(**msg, AssertKind::NullPointerDereference)
                    && self.get(cond) == Some(Value::NonNull) =>
                {
                    *target
                }
                TerminatorKind::Assert {
                    cond,
                    expected: true,
                    msg,
                    target,
                    unwind: UnwindAction::Unreachable,
                    ..
                } if matches!(&**msg,AssertKind::BoundsCheck{len,index} if self.get(len)==Some(Value::Length(self.capacity)) && self.get(cond)==Some(Value::Bound(self.number(index)?))) => {
                    *target
                }
                TerminatorKind::Drop {
                    place,
                    target,
                    unwind: UnwindAction::Unreachable,
                    ..
                } if place.as_local() == Some(owner) => {
                    let end = &blocks[*target];
                    if !assignments(end)?.is_empty()
                        || !matches!(end.terminator().kind, TerminatorKind::Return)
                    {
                        return None;
                    }
                    let Value::Byte(result) = self.values[RETURN_PLACE.as_usize()]? else {
                        return None;
                    };
                    self.code.push(r#"["free"]"#.into());
                    self.code.push(format!(r#"["return",{result}]"#));
                    return Some(());
                }
                _ => return None,
            };
        }
        None
    }
}

impl<'tcx> Function<'_, 'tcx> {
    pub(super) fn boxed(&mut self) -> Option<String> {
        let body = self.body;
        let start = &body.basic_blocks[START_BLOCK];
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
        if body.return_ty() != tcx.types.u8
            || body
                .args_iter()
                .any(|i| body.local_decls[i].ty != tcx.types.u8)
        {
            return None;
        }
        let mut b = Buffer {
            tcx,
            body,
            values: vec![None; body.local_decls.len()],
            next: body.arg_count + 1,
            code: vec![],
            capacity: 0,
        };
        for i in body.args_iter() {
            b.values[i.as_usize()] = Some(Value::Byte(i.as_usize()));
        }
        if !tcx.is_diagnostic_item(sym::box_new, id) {
            b.vector()?;
        } else {
            if tcx.allocator_kind(()) != Some(AllocatorKind::Default) {
                self.unsupported("Box with a custom or missing allocator");
            }
            let owner = destination.as_local()?;
            let ty = body.local_decls[owner].ty;
            if !ty.is_box_global(tcx) {
                return None;
            }
            let [arg] = &args[..] else {
                return None;
            };
            let setup = assignments(start)?;
            let values = match ty.boxed_ty()?.kind() {
                ty::Uint(UintTy::U8) if setup.is_empty() => vec![b.byte(&arg.node)?],
                ty::Array(element, len) if *element == tcx.types.u8 => {
                    let n = len.try_to_target_usize(tcx)?;
                    if !(1..=4096).contains(&n) {
                        return None;
                    }
                    let [(arr, Rvalue::Aggregate(kind, items))] = setup.as_slice() else {
                        return None;
                    };
                    if !matches!(**kind, AggregateKind::Array(_))
                        || arr.as_local()? != local(&arg.node)?
                        || items.len() != n as usize
                    {
                        return None;
                    }
                    items
                        .iter()
                        .map(|o| b.byte(o))
                        .collect::<Option<Vec<_>>>()?
                }
                _ => return None,
            };
            b.capacity = values.len();
            let alloc = b.code.len();
            b.code.push(format!(r#"["alloc",{}]"#, values.len()));
            for (offset, v) in values.iter().enumerate() {
                b.code.push(format!(r#"["store",{v},{offset}]"#));
            }
            b.finish(owner, *next)?;
            // Retain the original single-byte wire form for existing programs.
            if ty.boxed_ty()? == tcx.types.u8
                && b.code.len() == alloc + 5
                && let Some(Value::Byte(returned)) = b.values[RETURN_PLACE.as_usize()]
                && b.code[alloc + 2] == format!(r#"["load",{returned},0]"#)
            {
                b.code.clear();
                b.next = body.arg_count + 1;
                let slot = if let Some(n) = b.number(&arg.node) {
                    b.code.push(format!(r#"["const",0,{n}]"#));
                    0
                } else {
                    values[0]
                };
                b.code.push(format!(r#"["box",0,{slot}]"#));
                b.code.push(r#"["return",0]"#.into());
            }
        }
        self.types = vec!["u8"; b.next];
        Some(format!(
            r#"{{"args":{},"locals":{:?},"blocks":[[{}]]}}"#,
            body.arg_count,
            self.types,
            b.code.join(",")
        ))
    }
}
