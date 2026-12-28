//! Resolve exclusive borrows to the original scalar slots. A mutable
//! reference must have one statically known referent, even across branches.
//! Direct calls with exclusive arguments splice their control flow into the
//! caller, so every write reaches the same slots without a copy-out step.
use super::*;
use aggregate::Shape;
use rustc_middle::mir::BorrowKind;
use serde_json::{Value, json};

impl<'tcx> Function<'_, 'tcx> {
    pub(super) fn is_alias_assignment(&self, dst: &Place<'tcx>) -> bool {
        dst.as_local().is_some() && self.body.local_decls[dst.local].ty.is_mutable_ptr()
    }

    pub(super) fn resolve_aliases(&mut self) {
        let body = self.body;
        let mut pending = BTreeMap::new();
        for data in body.basic_blocks.iter() {
            for st in &data.statements {
                if let StatementKind::Assign(pair) = &st.kind
                    && self.is_alias_assignment(&pair.0)
                {
                    self.span = st.source_info.span;
                    let dst = pair.0.local.as_usize();
                    if dst <= body.arg_count || pending.insert(dst, (&pair.1, self.span)).is_some()
                    {
                        self.unsupported("mutable reference with multiple definitions");
                    }
                }
            }
            if let TerminatorKind::Call { destination, .. } = &data.terminator().kind
                && self.is_alias_assignment(destination)
            {
                self.unsupported("returning a mutable reference");
            }
        }
        for _ in 0..32 {
            if pending.is_empty() {
                return;
            }
            let before = pending.len();
            pending.retain(|&dst, &mut (value, span)| {
                self.span = span;
                let (src, borrow) = match value {
                    Rvalue::Ref(_, BorrowKind::Mut { .. }, p) => (p, true),
                    Rvalue::Use(Operand::Copy(p) | Operand::Move(p), _)
                        if p.as_local().is_some() =>
                    {
                        (p, false)
                    }
                    _ => self.unsupported("mutable borrow origin"),
                };
                if matches!(self.slots[src.local.as_usize()].shape, Shape::Unbound) {
                    return true;
                }
                let target = self.slot(src).clone();
                self.slots[dst] = if borrow {
                    Slot {
                        range: target.range.clone(),
                        shape: Shape::Borrow(Box::new(target)),
                    }
                } else {
                    target
                };
                false
            });
            if pending.len() == before {
                break;
            }
        }
        if !pending.is_empty() {
            self.unsupported("cyclic or deeply nested mutable borrow");
        }
    }

    pub(super) fn inline_mutation(
        &mut self,
        callee: Instance<'tcx>,
        args: &[&Operand<'tcx>],
        dst: &Place<'tcx>,
        next: usize,
        block: &mut Vec<String>,
    ) -> String {
        let tcx = self.graph.tcx;
        let id = callee.def_id();
        if self.graph.inline_stack.contains(&id)
            || self.graph.inline_stack.len() >= 16
            || self.graph.inline_count >= 512
        {
            self.unsupported("recursive or excessive mutable inlining");
        }
        let specialized = self.graph.concrete_mir(callee);
        let body = specialized.as_ref();
        if args.len() != body.arg_count
            || !(body.return_ty().is_unit()
                || matches!(body.return_ty().kind(), ty::Uint(UintTy::U8) | ty::Bool))
        {
            self.unsupported("mutable helper signature");
        }
        let out = self.slot(dst).range.clone();
        let mut bindings = Vec::new();
        for (&arg, formal) in args.iter().zip(body.args_iter()) {
            let ty = arg.ty(&self.body.local_decls, tcx);
            if ty != body.local_decls[formal].ty {
                self.unsupported("mutable helper ABI");
            }
            if ty.is_mutable_ptr() {
                let place = arg
                    .place()
                    .unwrap_or_else(|| self.unsupported("unresolved mutable argument"));
                let slot = self.slot(&place).clone();
                if !matches!(slot.shape, Shape::Borrow(_)) {
                    self.unsupported("unbound mutable argument");
                }
                bindings.push((Some(slot), Vec::new()));
            } else {
                bindings.push((None, self.fields(arg, block)));
            }
        }
        self.graph.inline_stack.push(id);
        self.graph.inline_count += 1;
        let mut inner = Function {
            graph: self.graph,
            id,
            body,
            types: std::mem::take(&mut self.types),
            slots: Vec::new(),
            extended: true,
            extra: Vec::new(),
            arity: 0,
            selected_index: None,
            aggregate_nodes: self.aggregate_nodes,
            span: body.span,
        };
        inner.layout(true);
        for (i, (alias, src)) in bindings.into_iter().enumerate() {
            if let Some(slot) = alias {
                inner.slots[i + 1] = slot;
            } else {
                inner.copy_fields(inner.slots[i + 1].range.clone(), src, block);
            }
        }
        inner.resolve_aliases();
        let result = inner.slots[0].range.clone();
        let code = inner.blocks();
        self.types = inner.types;
        self.aggregate_nodes = inner.aggregate_nodes;
        self.graph.inline_stack.pop();
        let base = self.body.basic_blocks.len() + self.extra.len();
        if base + code.len() > 65535 || out.len() != result.len() {
            self.unsupported("mutable helper expansion");
        }
        for raw in code {
            let mut instructions: Vec<Value> = serde_json::from_str(&raw).expect("lowered block");
            let term = instructions.last_mut().expect("terminator");
            let targets: &[usize] = match term[0].as_str().unwrap() {
                "return" => {
                    instructions.pop();
                    for (d, s) in out.clone().zip(result.clone()) {
                        instructions.push(json!(["copy", d, s]));
                    }
                    instructions.push(json!(["jump", next]));
                    self.extra
                        .push(serde_json::to_string(&instructions).unwrap());
                    continue;
                }
                "branch" => &[2, 3],
                "jump" => &[1],
                "call" => &[4],
                "abort" => &[],
                _ => self.unsupported("mutable helper terminator"),
            };
            for &k in targets {
                term[k] = json!(base + term[k].as_u64().unwrap() as usize);
            }
            self.extra
                .push(serde_json::to_string(&instructions).unwrap());
        }
        format!(r#"["jump",{base}]"#)
    }
}
