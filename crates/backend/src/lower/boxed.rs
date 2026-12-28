//! Linear ownership of scoped byte buffers. Translate a straight-line region
//! into one block. MIR locals holding pointers are symbolic and never escape.
//! No pointer value or allocator-specific layout crosses into the scalar IR.
extern crate rustc_ast;
mod arena;

use super::*;
use rustc_ast::expand::allocator::AllocatorKind;
use rustc_middle::mir::{
    AggregateKind, AssertKind, BorrowKind, CastKind, Local, NonDivergingIntrinsic, ProjectionElem,
    RETURN_PLACE, START_BLOCK,
};
use rustc_span::sym;

fn local(op: &Operand<'_>) -> Option<Local> {
    match op {
        Operand::Copy(p) | Operand::Move(p) => p.as_local(),
        _ => None,
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Value {
    Byte(usize),
    Owner(usize),
    VectorRef(usize),
    Array(usize),
    Pointer(usize),
    Address,
    IsNull,
    NonNull,
    Buffer(usize),
    Raw(usize),
    Length(usize, usize),
    Slice(usize, usize),
    Bound(usize, usize, u128),
    Proven,
    At(usize, usize),
}

struct Buffer<'a, 'tcx> {
    tcx: TyCtxt<'tcx>,
    body: &'a Body<'tcx>,
    values: Vec<Option<Value>>,
    code: Vec<String>,
    next: usize,
    arena: arena::Arena,
    arrays: Vec<Vec<usize>>,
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
        let (id, index) = match (self.values[p.local.as_usize()]?, &p.projection[..]) {
            (Value::At(id, index), [ProjectionElem::Deref]) => (id, index),
            (Value::Pointer(id), [ProjectionElem::Deref]) if self.arena.get(id)?.len() == 1 => {
                (id, 0)
            }
            (
                Value::Pointer(id),
                [
                    ProjectionElem::Deref,
                    ProjectionElem::ConstantIndex {
                        offset,
                        from_end: false,
                        ..
                    },
                ],
            ) => (id, *offset as usize),
            _ => return None,
        };
        self.arena.get(id)?.get(index).copied()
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

    fn assign(&mut self, p: &Place<'tcx>, r: &Rvalue<'tcx>) -> Option<()> {
        let Some(l) = p.as_local() else {
            if matches!(self.values[p.local.as_usize()], Some(Value::At(..)))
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
        if matches!(self.values[l.as_usize()], Some(Value::Owner(_))) {
            return None;
        }
        let dest = self.body.local_decls[l].ty;
        let value = match r {
            Rvalue::Use(Operand::Move(src), _)
                if matches!(self.values[src.local.as_usize()], Some(Value::Owner(_))) =>
            {
                if src.as_local().is_none() || self.body.local_decls[src.local].ty != dest {
                    return None;
                }
                self.values[src.local.as_usize()].take()?
            }
            Rvalue::Aggregate(kind, fields) if matches!(**kind, AggregateKind::Adt(..)) => {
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
                {
                    return None;
                }
                Value::Owner(self.arena.create())
            }
            Rvalue::Aggregate(kind, items)
                if matches!(**kind, AggregateKind::Array(_))
                    && (1..=4096).contains(&items.len()) =>
            {
                let slots = items
                    .iter()
                    .map(|o| self.byte(o))
                    .collect::<Option<Vec<_>>>()?;
                self.arrays.push(slots);
                Value::Array(self.arrays.len() - 1)
            }
            Rvalue::Repeat(x, len) => {
                let n = len.try_to_target_usize(self.tcx)?;
                if !(1..=4096).contains(&n) {
                    return None;
                }
                let src = self.byte(x)?;
                self.arrays.push(vec![src; n as usize]);
                Value::Array(self.arrays.len() - 1)
            }
            Rvalue::Ref(_, BorrowKind::Mut { .. }, src) if src.as_local().is_some() => {
                let Value::Owner(id) = self.values[src.local.as_usize()]? else {
                    return None;
                };
                Value::VectorRef(id)
            }
            Rvalue::Use(Operand::Copy(place), _)
                if let Some(Value::Owner(id)) = self.values[place.local.as_usize()] =>
            {
                match &place.projection[..] {
                    [ProjectionElem::Field(i, _)]
                        if i.as_usize() == 1 && dest == self.tcx.types.usize =>
                    {
                        Value::Length(id, self.arena.get(id)?.len())
                    }
                    fields
                        if fields.len() == 3
                            && fields.iter().all(
                                |p| matches!(p,ProjectionElem::Field(i,_) if i.as_usize()==0),
                            ) =>
                    {
                        Value::Buffer(id)
                    }
                    _ => return None,
                }
            }
            Rvalue::Cast(CastKind::Transmute, source, ty)
                if let Some(Value::Buffer(id)) = self.get(source)
                    && matches!(ty.kind(),ty::RawPtr(inner,_) if *inner==self.tcx.types.u8) =>
            {
                Value::Raw(id)
            }
            Rvalue::Aggregate(kind, args)
                if matches!(**kind,AggregateKind::RawPtr(ty,_) if matches!(ty.kind(),ty::Slice(inner) if *inner==self.tcx.types.u8))
                    && args.len() == 2
                    && let Some(Value::Raw(id)) = self.get(&args.raw[0])
                    && let Some(Value::Length(owner, len)) = self.get(&args.raw[1])
                    && owner == id
                    && self.arena.get(id)?.len() == len =>
            {
                Value::Slice(id, len)
            }
            Rvalue::BinaryOp(BinOp::Lt, pair)
                if let Some(Value::Length(id, len)) = self.get(&pair.1) =>
            {
                let i = self.number(&pair.0)?;
                if i >= len as u128 {
                    return None;
                }
                Value::Bound(id, len, i)
            }
            // Vec::len emits an assume that the length fits in isize.
            Rvalue::BinaryOp(BinOp::Le, pair)
                if let Some(Value::Length(_, len)) = self.get(&pair.0)
                    && len as u128 <= self.number(&pair.1)? =>
            {
                Value::Proven
            }
            Rvalue::Cast(CastKind::IntToInt, x, t)
                if *t == self.tcx.types.u8
                    && let Some(Value::Length(_, len)) = self.get(x) =>
            {
                let dst = self.temp()?;
                self.code.push(format!(r#"["const",{dst},{}]"#, len as u8));
                Value::Byte(dst)
            }
            Rvalue::Ref(_, BorrowKind::Shared | BorrowKind::Mut { .. }, src)
                if let Some(Value::Slice(id, len)) = self.values[src.local.as_usize()]
                    && self.arena.get(id)?.len() == len =>
            {
                match &src.projection[..] {
                    [ProjectionElem::Deref] => Value::Slice(id, len),
                    [
                        ProjectionElem::Deref,
                        ProjectionElem::ConstantIndex {
                            offset,
                            from_end: false,
                            ..
                        },
                    ] if *offset < len as u64 => Value::At(id, *offset as usize),
                    _ => return None,
                }
            }
            Rvalue::Cast(CastKind::BoxDerefTransmute, Operand::Copy(inner), _)
                if let Some(Value::Owner(id)) = self.values[inner.local.as_usize()]
                    && matches!(&inner.projection[..],[ProjectionElem::Field(i,_)] if i.as_usize()==0) =>
            {
                Value::Pointer(id)
            }
            Rvalue::Cast(CastKind::Transmute, source, t)
                if *t == self.tcx.types.usize
                    && matches!(self.get(source), Some(Value::Pointer(_))) =>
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
            _ if dest == self.tcx.types.u8 => Value::Byte(self.arithmetic(r)?),
            _ => return None,
        };
        self.values[l.as_usize()] = Some(value);
        Some(())
    }

    fn new_box(&mut self, dst: Local, arg: &Operand<'tcx>) -> Option<()> {
        let t = self.body.local_decls[dst].ty;
        if !t.is_box_global(self.tcx) {
            return None;
        }
        let slots = match t.boxed_ty()?.kind() {
            ty::Uint(UintTy::U8) => vec![self.byte(arg)?],
            ty::Array(inner, len) if *inner == self.tcx.types.u8 => {
                let Value::Array(index) = self.get(arg)? else {
                    return None;
                };
                let slots = self.arrays.get(index)?;
                if slots.len() != len.try_to_target_usize(self.tcx)? as usize {
                    return None;
                }
                slots.clone()
            }
            _ => return None,
        };
        let id = self.arena.create();
        for slot in slots {
            self.arena.push(id, slot, &mut self.code)?;
        }
        self.values[dst.as_usize()] = Some(Value::Owner(id));
        Some(())
    }

    fn lower(&mut self) -> Option<()> {
        let blocks = &self.body.basic_blocks;
        let mut next = START_BLOCK;
        for _ in 0..blocks.len() {
            let block = &blocks[next];
            for s in &block.statements {
                match &s.kind {
                    StatementKind::StorageLive(_)
                    | StatementKind::StorageDead(_)
                    | StatementKind::Nop => {}
                    StatementKind::Assign(a) => self.assign(&a.0, &a.1)?,
                    StatementKind::Intrinsic(i) if matches!(&**i,NonDivergingIntrinsic::Assume(x) if self.get(x)==Some(Value::Proven)) =>
                        {}
                    _ => return None,
                }
            }
            next = match &block.terminator().kind {
                TerminatorKind::Call {
                    func,
                    args,
                    target: Some(target),
                    destination,
                    unwind: UnwindAction::Unreachable,
                    ..
                } => {
                    let dst = destination.as_local()?;
                    if matches!(self.values[dst.as_usize()], Some(Value::Owner(_))) {
                        return None;
                    }
                    let (id, _) = func.const_fn_def()?;
                    if self.tcx.is_diagnostic_item(sym::box_new, id) {
                        let [arg] = &args[..] else {
                            return None;
                        };
                        self.new_box(dst, &arg.node)?;
                    } else if self.tcx.get_diagnostic_item(sym::Vec)?.krate == id.krate
                        && self.tcx.def_kind(id) == DefKind::AssocFn
                        && self.tcx.opt_item_name(id)?.as_str() == "push_mut"
                    {
                        let [this, value] = &args[..] else {
                            return None;
                        };
                        let Value::VectorRef(owner) = self.get(&this.node)? else {
                            return None;
                        };
                        let ty::Ref(_, inner, _) =
                            this.node.ty(&self.body.local_decls, self.tcx).kind()
                        else {
                            return None;
                        };
                        if !self
                            .tcx
                            .is_diagnostic_item(sym::Vec, inner.ty_adt_def()?.did())
                        {
                            return None;
                        }
                        let slot = self.byte(&value.node)?;
                        self.arena.push(owner, slot, &mut self.code)?;
                        self.values[dst.as_usize()] = None;
                    } else {
                        return None;
                    }
                    *target
                }
                TerminatorKind::Assert {
                    cond,
                    expected: true,
                    msg,
                    target,
                    unwind: UnwindAction::Unreachable,
                    ..
                } => {
                    match (&**msg, self.get(cond)?) {
                        (AssertKind::NullPointerDereference, Value::NonNull) => {}
                        (AssertKind::BoundsCheck { len, index }, Value::Bound(id, n, i))
                            if self.get(len) == Some(Value::Length(id, n))
                                && self.number(index) == Some(i) => {}
                        _ => return None,
                    }
                    *target
                }
                TerminatorKind::Drop {
                    place,
                    drop: None,
                    target,
                    unwind: UnwindAction::Unreachable,
                    ..
                } => {
                    let Value::Owner(owner) = self.values[place.as_local()?.as_usize()].take()?
                    else {
                        return None;
                    };
                    self.arena.release(owner, &mut self.code)?;
                    *target
                }
                TerminatorKind::Goto { target, .. } => *target,
                TerminatorKind::Return if self.arena.finished() => {
                    let Value::Byte(result) = self.values[RETURN_PLACE.as_usize()]? else {
                        return None;
                    };
                    self.code.push(format!(r#"["return",{result}]"#));
                    return Some(());
                }
                _ => return None,
            };
        }
        None
    }

    // Preserve the original wire representation and edit behavior for a
    // single Box<u8> copied straight to the return slot.
    fn compact(&mut self) {
        let TerminatorKind::Call {
            func,
            args,
            destination,
            ..
        } = &self.body.basic_blocks[START_BLOCK].terminator().kind
        else {
            return;
        };
        let Some((id, _)) = func.const_fn_def() else {
            return;
        };
        let Some(Value::Byte(result)) = self.values[RETURN_PLACE.as_usize()] else {
            return;
        };
        if !self.tcx.is_diagnostic_item(sym::box_new, id)
            || destination
                .ty(&self.body.local_decls, self.tcx)
                .ty
                .boxed_ty()
                != Some(self.tcx.types.u8)
        {
            return;
        }
        let constant = self.number(&args[0].node);
        let offset = usize::from(constant.is_some());
        if self.code.len() != offset + 5
            || self.code[offset] != r#"["alloc",1]"#
            || self.code[offset + 2] != format!(r#"["load",{result},0]"#)
        {
            return;
        }
        let slot = if let Some(x) = constant {
            self.code[0] = format!(r#"["const",0,{x}]"#);
            0
        } else if let Some(arg) = local(&args[0].node)
            && (1..=self.body.arg_count).contains(&arg.as_usize())
        {
            arg.as_usize()
        } else {
            return;
        };
        self.code.truncate(offset);
        self.code.push(format!(r#"["box",0,{slot}]"#));
        self.code.push(r#"["return",0]"#.into());
        self.next = self.body.arg_count + 1;
    }
}

impl<'tcx> Function<'_, 'tcx> {
    pub(super) fn boxed(&mut self) -> Option<String> {
        let body = self.body;
        let tcx = self.graph.tcx;
        if body.return_ty() != tcx.types.u8
            || body
                .args_iter()
                .any(|i| body.local_decls[i].ty != tcx.types.u8)
            || !body.local_decls.iter().any(|l| {
                l.ty.is_box_global(tcx)
                    || l.ty
                        .ty_adt_def()
                        .is_some_and(|def| tcx.is_diagnostic_item(sym::Vec, def.did()))
            })
            || tcx.allocator_kind(()) != Some(AllocatorKind::Default)
        {
            return None;
        }
        let mut b = Buffer {
            tcx,
            body,
            values: vec![None; body.local_decls.len()],
            next: body.arg_count + 1,
            code: vec![],
            arena: arena::Arena::default(),
            arrays: vec![],
        };
        for i in body.args_iter() {
            b.values[i.as_usize()] = Some(Value::Byte(i.as_usize()));
        }
        b.lower()?;
        b.compact();
        self.types = vec!["u8"; b.next];
        Some(format!(
            r#"{{"args":{},"locals":{:?},"blocks":[[{}]]}}"#,
            body.arg_count,
            self.types,
            b.code.join(",")
        ))
    }
}
