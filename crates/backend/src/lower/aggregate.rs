//! Scalar replacement for values with no observable representation.
//! Field indices are MIR indices. No native ABI, bytes, pointer identity or
//! niche encodings cross this boundary. Read-only borrows are value snapshots.
use super::*;
use rustc_middle::mir::{AggregateKind, BorrowKind, CastKind, Const, ProjectionElem};
use std::ops::Range;

#[derive(Clone)]
pub(super) struct Slot {
    pub(super) range: Range<usize>,
    pub(super) shape: Shape,
}

#[derive(Clone)]
pub(super) enum Shape {
    Unbound,
    Scalar,
    Fields(Vec<Slot>),
    Array(Vec<Slot>),
    Variants(Vec<(u8, Slot)>),
    Borrow(Box<Slot>),
}

impl Slot {
    fn leaf(i: usize) -> Self {
        Self {
            range: i..i + 1,
            shape: Shape::Scalar,
        }
    }
}

impl<'tcx> Function<'_, 'tcx> {
    fn temp(&mut self, ty: &'static str) -> usize {
        let i = self.types.len();
        if i >= 65534 {
            self.unsupported("too many scalar locals");
        }
        self.types.push(ty);
        i
    }

    fn literal(&mut self, ty: &'static str, bits: u128, block: &mut Vec<String>) -> usize {
        if bits > 255 || (ty == "bool" && bits > 1) {
            self.unsupported("constant outside byte range");
        }
        let i = self.temp(ty);
        block.push(format!(r#"["const",{i},{bits}]"#));
        i
    }

    fn allocate(&mut self, ty: Ty<'tcx>, depth: usize) -> Slot {
        self.aggregate_nodes += 1;
        if depth > 12 || self.aggregate_nodes > 65535 {
            self.unsupported("recursive, large or deeply nested aggregate");
        }
        let tcx = self.graph.tcx;
        if ty.is_unsafe_cell() {
            self.unsupported("interior mutability");
        }
        let start = self.types.len();
        let shape = match ty.kind() {
            ty::Uint(UintTy::U8) | ty::Bool => return Slot::leaf(self.temp(self.ty(ty))),
            ty::Tuple(fields) => {
                Shape::Fields(fields.iter().map(|t| self.allocate(t, depth + 1)).collect())
            }
            ty::Array(element, len) => {
                let n = len
                    .try_to_target_usize(tcx)
                    .filter(|&v| v <= 255)
                    .unwrap_or_else(|| self.unsupported("array length"));
                Shape::Array((0..n).map(|_| self.allocate(*element, depth + 1)).collect())
            }
            ty::Ref(_, inner, mutability) if !mutability.is_mut() => {
                if !inner.is_freeze(tcx, ty::TypingEnv::fully_monomorphized()) {
                    self.unsupported("shared reference with interior mutability");
                }
                Shape::Borrow(Box::new(self.allocate(*inner, depth + 1)))
            }
            ty::Adt(def, _) if def.is_union() => self.unsupported("union"),
            ty::Adt(def, args) if def.is_struct() => Shape::Fields(
                def.non_enum_variant()
                    .fields
                    .iter()
                    .map(|f| {
                        self.allocate(
                            tcx.normalize_erasing_regions(
                                ty::TypingEnv::fully_monomorphized(),
                                f.ty(tcx, *args),
                            ),
                            depth + 1,
                        )
                    })
                    .collect(),
            ),
            ty::Adt(def, args) if def.is_enum() => {
                self.temp("u8");
                let mut variants = Vec::new();
                for (id, variant) in def.variants().iter_enumerated() {
                    let tag = u8::try_from(def.discriminant_for_variant(tcx, id).val)
                        .unwrap_or_else(|_| {
                            self.unsupported("enum discriminant outside byte range")
                        });
                    let idx = self.types.len();
                    let fields = variant
                        .fields
                        .iter()
                        .map(|f| {
                            self.allocate(
                                tcx.normalize_erasing_regions(
                                    ty::TypingEnv::fully_monomorphized(),
                                    f.ty(tcx, *args),
                                ),
                                depth + 1,
                            )
                        })
                        .collect();
                    variants.push((
                        tag,
                        Slot {
                            range: idx..self.types.len(),
                            shape: Shape::Fields(fields),
                        },
                    ));
                }
                Shape::Variants(variants)
            }
            ty::Closure(_, args) => Shape::Fields(
                args.as_closure()
                    .upvar_tys()
                    .iter()
                    .map(|t| self.allocate(t, depth + 1))
                    .collect(),
            ),
            _ => self.unsupported(format!("type {ty}")),
        };
        Slot {
            range: start..self.types.len(),
            shape,
        }
    }

    pub(super) fn layout(&mut self, inlined: bool) {
        // Allow wide locals only when every definition proves a byte range.
        // Do not silently truncate ordinary usize arithmetic or arguments.
        let mut wide = vec![false; self.body.local_decls.len()];
        for (i, d) in self.body.local_decls.iter_enumerated() {
            self.span = d.source_info.span;
            let slot = match d.ty.kind() {
                ty::Ref(_, inner, mutability) if mutability.is_mut() => {
                    if inner.is_ref() {
                        self.unsupported("mutable reference to a reference");
                    }
                    if i.as_usize() == 0 || (!inlined && i.as_usize() <= self.body.arg_count) {
                        self.unsupported("escaping mutable reference");
                    }
                    Slot {
                        range: 0..0,
                        shape: Shape::Unbound,
                    }
                }
                ty::Int(ty::IntTy::Isize) | ty::Uint(UintTy::Usize)
                    if i.as_usize() > self.body.arg_count =>
                {
                    wide[i.as_usize()] = true;
                    Slot::leaf(self.temp("u8"))
                }
                _ => self.allocate(d.ty, 0),
            };
            if i.as_usize() == 0
                && !matches!(slot.shape, Shape::Scalar)
                && !(inlined && d.ty.is_unit())
            {
                self.unsupported("non-scalar return");
            }
            self.slots.push(slot);
            if !inlined && i.as_usize() == self.body.arg_count {
                self.arity = self.types.len() - 1;
            }
        }
        for data in self.body.basic_blocks.iter() {
            for s in &data.statements {
                if let StatementKind::Assign(a) = &s.kind
                    && wide[a.0.local.as_usize()]
                {
                    self.span = s.source_info.span;
                    match &a.1 {
                        Rvalue::Discriminant(..) => (),
                        Rvalue::Cast(CastKind::IntToInt, src, _)
                            if src.ty(&self.body.local_decls, self.graph.tcx)
                                == self.graph.tcx.types.u8 => {}
                        _ => self.unsupported("wide integer assignment"),
                    }
                }
            }
            if let TerminatorKind::Call { destination, .. } = &data.terminator().kind
                && wide[destination.local.as_usize()]
            {
                self.unsupported("wide integer call result");
            }
        }
    }

    pub(super) fn slot(&self, p: &Place<'tcx>) -> &Slot {
        self.project(p, p.projection.len())
    }

    fn project(&self, p: &Place<'tcx>, depth: usize) -> &Slot {
        let mut slot = &self.slots[p.local.as_usize()];
        for elem in p.projection.iter().take(depth) {
            slot = match (elem, &slot.shape) {
                (ProjectionElem::Field(i, _), Shape::Fields(v)) => v.get(i.as_usize()),
                (ProjectionElem::Index(k), Shape::Array(v)) => self
                    .selected_index
                    .and_then(|(index, j)| if index == k { v.get(j) } else { None }),
                (
                    ProjectionElem::ConstantIndex {
                        offset,
                        from_end: false,
                        ..
                    },
                    Shape::Array(v),
                ) => v.get(offset as usize),
                (ProjectionElem::Downcast(_, i), Shape::Variants(v)) => {
                    v.get(i.as_usize()).map(|item| &item.1)
                }
                (ProjectionElem::Deref, Shape::Borrow(s)) => Some(s.as_ref()),
                _ => None,
            }
            .unwrap_or_else(|| self.unsupported(format!("projection {p:?}")));
        }
        slot
    }

    pub(super) fn scalar(&self, p: &Place<'tcx>) -> usize {
        let slot = self.slot(p);
        if !matches!(slot.shape, Shape::Scalar) {
            self.unsupported("non-scalar operand");
        }
        slot.range.start
    }

    pub(super) fn copy_fields(
        &mut self,
        dst: Range<usize>,
        src: Vec<usize>,
        block: &mut Vec<String>,
    ) {
        if dst.len() != src.len() {
            self.unsupported("aggregate width mismatch");
        }
        // Snapshot all overlapping operands before the first destination write.
        let pairs = dst
            .clone()
            .zip(src)
            .map(|(d, s)| {
                if self.types[d] != self.types[s] {
                    self.unsupported("aggregate field type mismatch");
                }
                if dst.contains(&s) && d != s {
                    let tmp = self.temp(self.types[s]);
                    block.push(format!(r#"["copy",{tmp},{s}]"#));
                    (d, tmp)
                } else {
                    (d, s)
                }
            })
            .collect::<Vec<_>>();
        for (d, s) in pairs {
            if d != s {
                block.push(format!(r#"["copy",{d},{s}]"#));
            }
        }
    }

    fn tag(&self, slot: &Slot, index: usize, block: &mut Vec<String>) -> Range<usize> {
        let Shape::Variants(variants) = &slot.shape else {
            self.unsupported("variant of non-enum")
        };
        let (tag, active) = &variants[index];
        block.push(format!(r#"["const",{},{tag}]"#, slot.range.start));
        for i in slot.range.start + 1..slot.range.end {
            if !active.range.contains(&i) {
                block.push(format!(r#"["const",{i},0]"#));
            }
        }
        active.range.clone()
    }

    pub(super) fn set_tag(&self, p: &Place<'tcx>, index: usize, block: &mut Vec<String>) {
        self.tag(self.slot(p), index, block);
    }

    fn constant(&mut self, c: Const<'tcx>, block: &mut Vec<String>) -> Vec<usize> {
        let tcx = self.graph.tcx;
        let env = ty::TypingEnv::fully_monomorphized();
        let ty = c.ty();
        match ty.kind() {
            _ if ty.is_unit() => vec![],
            ty::Array(..) | ty::Tuple(..) | ty::Adt(..) => {
                let slot = self.allocate(ty, 0);
                let value = c
                    .eval(tcx, env, self.span)
                    .unwrap_or_else(|_| self.unsupported("unevaluated constant"));
                let parts = tcx
                    .try_destructure_mir_constant_for_user_output(value, ty)
                    .unwrap_or_else(|| self.unsupported("opaque aggregate constant"));
                let dst = if ty.is_enum() {
                    self.tag(&slot, parts.variant.unwrap().as_usize(), block)
                } else {
                    slot.range.clone()
                };
                let src = parts
                    .fields
                    .iter()
                    .flat_map(|&(v, t)| self.constant(Const::Val(v, t), block))
                    .collect();
                self.copy_fields(dst, src, block);
                slot.range.collect()
            }
            _ => {
                let bits = c
                    .try_eval_bits(tcx, env)
                    .unwrap_or_else(|| self.unsupported("non-scalar constant"));
                let ty = if ty == tcx.types.usize || ty == tcx.types.isize {
                    "u8"
                } else {
                    self.ty(ty)
                };
                vec![self.literal(ty, bits, block)]
            }
        }
    }

    pub(super) fn fields(&mut self, v: &Operand<'tcx>, block: &mut Vec<String>) -> Vec<usize> {
        match v {
            Operand::Constant(c) => self.constant(c.const_, block),
            Operand::Move(p) | Operand::Copy(p) => self.slot(p).range.clone().collect(),
            _ => self.unsupported("aggregate operand"),
        }
    }

    pub(super) fn assign_fields(
        &mut self,
        p: &Place<'tcx>,
        value: &Rvalue<'tcx>,
        block: &mut Vec<String>,
    ) {
        if p.projection
            .iter()
            .any(|e| matches!(e, ProjectionElem::Deref))
            && !self.body.local_decls[p.local].ty.is_mutable_ptr()
        {
            self.unsupported("write through shared reference");
        }
        let dst = self.slot(p).clone();
        let target = dst.range.clone();
        match value {
            Rvalue::Use(v, _) => {
                let src = self.fields(v, block);
                self.copy_fields(target, src, block);
            }
            Rvalue::Ref(_, BorrowKind::Shared, place) => {
                let src = self.slot(place).range.clone().collect();
                self.copy_fields(target, src, block);
            }
            Rvalue::Discriminant(place) => {
                let src = self.slot(place);
                if !matches!(src.shape, Shape::Variants(_)) {
                    self.unsupported("non-enum discriminant");
                }
                self.copy_fields(target, vec![src.range.start], block);
            }
            Rvalue::Aggregate(kind, inputs) => {
                let src: Vec<_> = inputs.iter().flat_map(|v| self.fields(v, block)).collect();
                let target = if let AggregateKind::Adt(_, index, ..) = **kind
                    && matches!(dst.shape, Shape::Variants(_))
                {
                    if src.iter().any(|i| target.contains(i)) {
                        self.unsupported("overlapping enum construction");
                    }
                    self.tag(&dst, index.as_usize(), block)
                } else {
                    target
                };
                self.copy_fields(target, src, block);
            }
            Rvalue::Repeat(v, len) => {
                let n = len
                    .try_to_target_usize(self.graph.tcx)
                    .filter(|&n| n <= 255)
                    .unwrap_or_else(|| self.unsupported("repeat length"));
                let src = self.fields(v, block).repeat(n as usize);
                self.copy_fields(target, src, block);
            }
            Rvalue::Cast(CastKind::IntToInt, v, _) => {
                let src = self.fields(v, block);
                self.copy_fields(target, src, block);
            }
            Rvalue::BinaryOp(op @ (BinOp::AddWithOverflow | BinOp::SubWithOverflow), operands) => {
                let a = self.operand(&operands.0, block);
                let b = self.operand(&operands.1, block);
                let tmp = self.temp("u8");
                let d = target.start;
                let overflow = d + 1;
                if *op == BinOp::AddWithOverflow {
                    block.push(format!(r#"["add",{tmp},{a},{b}]"#));
                    block.push(format!(r#"["lt",{overflow},{tmp},{a}]"#));
                } else {
                    block.push(format!(r#"["sub",{tmp},{a},{b}]"#));
                    block.push(format!(r#"["lt",{overflow},{a},{b}]"#));
                }
                block.push(format!(r#"["copy",{d},{tmp}]"#));
            }
            _ => self.assign(self.scalar(p), value, block),
        }
    }
}

impl Function<'_, '_> {
    pub(super) fn switch(
        &mut self,
        i: usize,
        targets: &rustc_middle::mir::SwitchTargets,
    ) -> String {
        let mut other = targets.otherwise().as_usize();
        for (bits, target) in targets.iter() {
            let mut instructions = vec![];
            let c = self.literal("u8", bits, &mut instructions);
            let cond = self.temp("bool");
            instructions.push(format!(r#"["eq",{cond},{i},{c}]"#));
            instructions.push(format!(
                r#"["branch",{cond},{},{other}]"#,
                target.as_usize()
            ));
            other = self.body.basic_blocks.len() + self.extra.len();
            self.extra.push(format!("[{}]", instructions.join(",")));
        }
        format!(r#"["jump",{other}]"#)
    }
}

extern crate rustc_ast;

impl<'tcx> Function<'_, 'tcx> {
    /// An assertion may call user code even with panic=abort. Only reproduce
    /// panic handlers whose entire reachable behavior is known.
    pub(super) fn panic_block(&mut self) -> usize {
        let tcx = self.graph.tcx;
        let handler = tcx
            .lang_items()
            .panic_impl()
            .filter(|id| tcx.is_mir_available(*id))
            .unwrap_or_else(|| self.unsupported("missing panic handler MIR"));
        let body = tcx.optimized_mir(handler);
        let id = self.body.basic_blocks.len() + self.extra.len();
        let mut bb = rustc_middle::mir::START_BLOCK;
        for _ in 0..body.basic_blocks.len() {
            let data = &body.basic_blocks[bb];
            if data.statements.iter().any(|s| {
                !matches!(
                    s.kind,
                    StatementKind::StorageLive(_)
                        | StatementKind::StorageDead(_)
                        | StatementKind::Nop
                )
            }) {
                self.unsupported("custom panic handler statements");
            }
            match &data.terminator().kind {
                TerminatorKind::Goto { target, .. } => bb = *target,
                TerminatorKind::InlineAsm {
                    template,
                    operands,
                    targets,
                    ..
                } if operands.is_empty()
                    && targets.is_empty()
                    && matches!(*template,[rustc_ast::ast::InlineAsmTemplatePiece::String(s)] if s=="ud2") =>
                {
                    self.extra.push(r#"[["abort"]]"#.into());
                    return id;
                }
                _ => self.unsupported("custom panic handler"),
            }
        }
        self.extra.push(format!(r#"[["jump",{id}]]"#));
        id
    }

    /// Dispatch the assignment once per possible index. This supports both
    /// reads and read-modify-writes, including via a mutable array alias.
    /// Multiple accesses in one statement must share the same dynamic index.
    pub(super) fn indexed_assignment(
        &mut self,
        p: &Place<'tcx>,
        value: &Rvalue<'tcx>,
        block: &mut Vec<String>,
    ) -> Option<usize> {
        let mut selected = None;
        let mut count = usize::MAX;
        let mut inspect = |place: &Place<'tcx>| {
            for (depth, elem) in place.projection.iter().enumerate() {
                let ProjectionElem::Index(k) = elem else {
                    continue;
                };
                if selected.is_some_and(|i| i != k) {
                    self.unsupported("multiple dynamic indices");
                }
                let Shape::Array(values) = &self.project(place, depth).shape else {
                    self.unsupported("non-array indexing")
                };
                selected = Some(k);
                count = count.min(values.len());
            }
        };
        inspect(p);
        let mut operand = |v: &Operand<'tcx>| {
            if let Some(src) = v.place() {
                inspect(&src)
            }
        };
        match value {
            Rvalue::Use(v, _) | Rvalue::UnaryOp(_, v) | Rvalue::Cast(_, v, _) => operand(v),
            Rvalue::BinaryOp(_, pair) => {
                operand(&pair.0);
                operand(&pair.1);
            }
            _ => (),
        }
        let index = selected?;
        let i = self.slots[index.as_usize()].range.start;
        let join = self.extra.len();
        let n = self.body.basic_blocks.len();
        self.extra.push(String::new());
        let mut fallback = self.panic_block();
        for j in (0..count).rev() {
            let mut code = Vec::new();
            self.selected_index = Some((index, j));
            self.assign_fields(p, value, &mut code);
            self.selected_index = None;
            code.push(format!(r#"["jump",{}]"#, n + join));
            let yes = n + self.extra.len();
            self.extra.push(format!("[{}]", code.join(",")));
            let mut compare = Vec::new();
            let c = self.literal("u8", j as u128, &mut compare);
            let test = self.temp("bool");
            compare.push(format!(r#"["eq",{test},{i},{c}]"#));
            compare.push(format!(r#"["branch",{test},{yes},{fallback}]"#));
            fallback = n + self.extra.len();
            self.extra.push(format!("[{}]", compare.join(",")));
        }
        block.push(format!(r#"["jump",{fallback}]"#));
        Some(join)
    }
}

impl<'tcx> Function<'_, 'tcx> {
    // Guards borrow only byte slots. No pointer, nested drop glue or
    // destructor result can cross the function boundary.
    fn guard_destructor(&self, ty: Ty<'tcx>) -> Option<DefId> {
        let tcx = self.graph.tcx;
        let ty::Adt(def, args) = ty.kind() else {
            return None;
        };
        if !def.is_struct()
            || args
                .iter()
                .any(|a| !matches!(a.kind(), ty::GenericArgKind::Lifetime(_)))
        {
            return None;
        }
        let fields = &def.non_enum_variant().fields;
        if fields.is_empty()
            || !fields.iter().all(|field| {
                let t = tcx.normalize_erasing_regions(
                    ty::TypingEnv::fully_monomorphized(),
                    field.ty(tcx, *args),
                );
                matches!(t.kind(),ty::Ref(_,inner,m) if *inner==tcx.types.u8 && m.is_mut())
            })
        {
            return None;
        }
        Some(def.destructor(tcx)?.did)
    }

    // Follow normal edges in MIR order. An explicit std::mem::drop may move
    // its guard to a temporary, so transfer its aliases before consuming it.
    pub(super) fn guard(&mut self) -> Option<String> {
        let body = self.body;
        let mut next = rustc_middle::mir::START_BLOCK;
        let mut block = vec![];
        if !matches!(
            body.basic_blocks[next].terminator().kind,
            TerminatorKind::Drop { .. }
        ) {
            return None;
        }
        for step in 0..body.basic_blocks.len() {
            let data = &body.basic_blocks[next];
            match &data.terminator().kind {
                TerminatorKind::Drop {
                    place,
                    target,
                    unwind: UnwindAction::Unreachable,
                    drop: None,
                    ..
                } => {
                    let Some((local, destructor)) = place.as_local().and_then(|local| {
                        self.guard_destructor(body.local_decls[local].ty)
                            .map(|did| (local, did))
                    }) else {
                        if step == 0 {
                            return None;
                        }
                        self.unsupported("mixed Drop scope");
                    };
                    if step == 0 {
                        self.guard_slots(None);
                    }
                    self.guard_statements(data, &mut block);
                    let guard = self.slot(place).clone();
                    if !matches!(guard.shape, Shape::Fields(ref fields) if !fields.is_empty()) {
                        self.unsupported("uninitialized Drop guard");
                    }
                    self.slots[local.as_usize()].shape = Shape::Unbound;
                    self.emit_guard(destructor, guard, &mut block);
                    next = *target;
                }
                TerminatorKind::Return => {
                    self.guard_statements(data, &mut block);
                    block.push(r#"["return",0]"#.into());
                    return Some(format!(
                        r#"{{"args":{},"locals":{:?},"blocks":[[{}]]}}"#,
                        self.arity,
                        self.types,
                        block.join(",")
                    ));
                }
                _ => self.unsupported("non-linear Drop scope"),
            }
        }
        self.unsupported("cyclic Drop scope");
    }

    fn emit_guard(&mut self, destructor: DefId, guard: Slot, block: &mut Vec<String>) {
        let tcx = self.graph.tcx;
        if !tcx.is_mir_available(destructor) {
            self.unsupported("missing Drop MIR");
        }
        let drop_body = tcx.optimized_mir(destructor);
        let drop = &drop_body.basic_blocks[rustc_middle::mir::START_BLOCK];
        if drop_body.basic_blocks.len() != 1
            || !matches!(drop.terminator().kind, TerminatorKind::Return)
        {
            self.unsupported("non-linear Drop");
        }
        let mut nested = Function {
            graph: self.graph,
            id: destructor,
            body: drop_body,
            types: std::mem::take(&mut self.types),
            slots: vec![],
            extended: true,
            extra: vec![],
            arity: 0,
            selected_index: None,
            aggregate_nodes: 0,
            span: drop_body.span,
        };
        nested.guard_slots(Some(guard));
        nested.guard_statements(drop, block);
        self.types = nested.types;
    }

    fn guard_slots(&mut self, receiver: Option<Slot>) {
        for (i, d) in self.body.local_decls.iter_enumerated() {
            let slot = if i.as_usize() == 1
                && let Some(ref s) = receiver
            {
                Slot {
                    range: s.range.clone(),
                    shape: Shape::Borrow(Box::new(s.clone())),
                }
            } else if i.as_usize() == 0 && receiver.is_some()
                || (i.as_usize() > self.body.arg_count && self.guard_destructor(d.ty).is_some())
                || (d.ty.is_mutable_ptr() && d.ty.is_ref() && i.as_usize() > self.body.arg_count)
            {
                Slot {
                    range: 0..0,
                    shape: Shape::Fields(vec![]),
                }
            } else {
                Slot::leaf(self.temp(self.ty(d.ty)))
            };
            self.slots.push(slot);
        }
    }

    fn guard_statements(
        &mut self,
        data: &rustc_middle::mir::BasicBlockData<'tcx>,
        block: &mut Vec<String>,
    ) {
        for st in &data.statements {
            self.span = st.source_info.span;
            let pair = match &st.kind {
                StatementKind::StorageLive(_)
                | StatementKind::StorageDead(_)
                | StatementKind::Nop => continue,
                StatementKind::Assign(pair) => pair,
                _ => self.unsupported("Drop statement"),
            };
            let (dst, v) = pair.as_ref();
            let local = dst.local.as_usize();
            let alias = match v {
                Rvalue::Ref(_, BorrowKind::Mut { .. }, p)
                    if p.as_local().is_some()
                        && self.body.local_decls[p.local].ty == self.graph.tcx.types.u8 =>
                {
                    let s = self.slot(p).clone();
                    Slot {
                        range: s.range.clone(),
                        shape: Shape::Borrow(Box::new(s)),
                    }
                }
                Rvalue::Use(Operand::Copy(p) | Operand::Move(p), _)
                    if matches!(self.slot(p).shape, Shape::Borrow(_)) =>
                {
                    self.slot(p).clone()
                }
                Rvalue::Use(Operand::Move(p), _)
                    if p.as_local().is_some()
                        && self
                            .guard_destructor(self.body.local_decls[p.local].ty)
                            .is_some() =>
                {
                    let moved = self.slot(p).clone();
                    self.slots[p.local.as_usize()].shape = Shape::Unbound;
                    moved
                }
                Rvalue::Aggregate(_, fields)
                    if self
                        .guard_destructor(self.body.local_decls[dst.local].ty)
                        .is_some() =>
                {
                    let aliases = fields
                        .iter()
                        .map(|field| {
                            let src = field
                                .place()
                                .unwrap_or_else(|| self.unsupported("nonlocal guard reference"));
                            let s = self.slot(&src).clone();
                            if !matches!(s.shape, Shape::Borrow(_)) {
                                self.unsupported("invalid guard reference");
                            }
                            s
                        })
                        .collect();
                    Slot {
                        range: 0..0,
                        shape: Shape::Fields(aliases),
                    }
                }
                Rvalue::Use(Operand::Constant(c), _) if c.const_.ty().is_unit() && local == 0 => {
                    continue;
                }
                _ => {
                    self.assign(self.scalar(dst), v, block);
                    continue;
                }
            };
            if dst.as_local().is_none() || local <= self.body.arg_count {
                self.unsupported("escaping mutable reference");
            }
            self.slots[local] = alias;
        }
    }
}
