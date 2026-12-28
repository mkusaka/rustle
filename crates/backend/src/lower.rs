//! Walk the reachable call graph from a zero-argument entry function.
//! Reject unsupported MIR at its original source span rather than guessing.
use rustc_data_structures::fingerprint::Fingerprint;
use rustc_data_structures::stable_hash::{StableHash, StableHasher};
use rustc_hir::def::DefKind;
use rustc_hir::def_id::DefId;
use rustc_middle::mir::{
    BinOp, Body, Operand, Place, Rvalue, StatementKind, TerminatorKind, UnOp, UnwindAction,
};
use rustc_middle::ty::{self, Instance, Ty, TyCtxt, UintTy};
use rustc_span::Span;
use std::collections::BTreeMap;

/// Each body is already in the daemon's wire format. Only explicit dumps,
/// reference drivers and single-shot compilation need a whole-program file.
pub struct Program {
    pub functions: BTreeMap<String, String>,
    pub mir_ns: u128,
}

impl Program {
    pub fn json(&self) -> String {
        let mut output = String::from(r#"{"version":1,"functions":{"#);
        for (i, (key, body)) in self.functions.iter().enumerate() {
            if i != 0 {
                output.push(',');
            }
            output.push('"');
            output.push_str(key);
            output.push_str(r#"": "#);
            output.push_str(body);
        }
        output.push_str(r#"},"entry":"entry"}"#);
        output
    }
}

pub fn program(tcx: TyCtxt<'_>) -> Program {
    let start = std::time::Instant::now();
    let entry = tcx
        .hir_body_owners()
        .map(|id| id.to_def_id())
        .find(|&id| {
            tcx.def_kind(id) == DefKind::Fn
                && tcx.parent(id).is_crate_root()
                && tcx.item_name(id).as_str() == "entry"
        })
        .unwrap_or_else(|| {
            tcx.dcx()
                .fatal("Rustle requires a crate-root fn entry() -> u8")
        });
    if tcx.generics_of(entry).count() != 0 {
        tcx.dcx()
            .span_fatal(tcx.def_span(entry), "Rustle requires a non-generic entry");
    }
    let mut graph = Graph {
        tcx,
        entry,
        todo: vec![Instance::mono(tcx, entry)],
        calls: vec![],
    };
    let mut functions = BTreeMap::new();
    let mut signatures = BTreeMap::new();
    while let Some(instance) = graph.todo.pop() {
        let id = instance.def_id();
        let name = graph.name(instance);
        if functions.contains_key(&name) {
            continue;
        }
        if !tcx.is_mir_available(id) {
            tcx.dcx().span_fatal(
                tcx.def_span(id),
                format!(
                    "Rustle requires MIR (build dependencies with -Zalways-encode-mir): {}",
                    tcx.def_path_str(id)
                ),
            );
        }
        let original = tcx.optimized_mir(id);
        // Only materialize a copy for a generic body. In particular, resolve
        // projection types and nested calls using the concrete arguments.
        let specialized;
        let body = if instance.args.is_empty() {
            original
        } else {
            specialized = instance
                .try_instantiate_mir_and_normalize_erasing_regions(
                    tcx,
                    ty::TypingEnv::fully_monomorphized(),
                    ty::EarlyBinder::bind(tcx, original.clone()),
                )
                .unwrap_or_else(|_| {
                    tcx.dcx()
                        .span_fatal(original.span, "Rustle failed to normalize generic MIR")
                });
            &specialized
        };
        if id == entry && (body.arg_count != 0 || body.return_ty() != tcx.types.u8) {
            tcx.dcx()
                .span_fatal(body.span, "Rustle requires fn entry() -> u8");
        }
        let mut f = Function {
            graph: &mut graph,
            id,
            body,
            types: Vec::new(),
            span: body.span,
        };
        functions.insert(name.clone(), f.lower());
        signatures.insert(name, f.types[..=body.arg_count].to_vec());
    }
    // Check the lowered cross-crate ABI before transferring any changed body.
    for (callee, signature, span) in graph.calls {
        if signatures.get(&callee) != Some(&signature) {
            tcx.dcx()
                .span_fatal(span, "Rustle: invalid lowered call signature");
        }
    }
    Program {
        functions,
        mir_ns: start.elapsed().as_nanos(),
    }
}

struct Graph<'tcx> {
    tcx: TyCtxt<'tcx>,
    entry: DefId,
    todo: Vec<Instance<'tcx>>,
    calls: Vec<(String, Vec<&'static str>, Span)>,
}

impl<'tcx> Graph<'tcx> {
    fn name(&self, instance: Instance<'tcx>) -> String {
        if self.entry == instance.def_id() {
            "entry".to_owned()
        } else {
            let hash = self.tcx.with_stable_hashing_context(|mut hcx| {
                let mut hasher = StableHasher::new();
                hcx.while_hashing_spans(false, |ctx| instance.stable_hash(ctx, &mut hasher));
                hasher.finish::<Fingerprint>()
            });
            format!("f{:032x}", u128::from_le_bytes(hash.to_le_bytes()))
        }
    }
}

struct Function<'a, 'tcx> {
    graph: &'a mut Graph<'tcx>,
    id: DefId,
    body: &'a Body<'tcx>,
    types: Vec<&'static str>,
    span: Span,
}

impl<'tcx> Function<'_, 'tcx> {
    fn unsupported(&self, what: impl std::fmt::Display) -> ! {
        let tcx = self.graph.tcx;
        tcx.dcx().span_fatal(
            self.span,
            format!(
                "Rustle: unsupported {what} in {}",
                tcx.def_path_str(self.id)
            ),
        );
    }

    fn ty(&self, ty: Ty<'tcx>) -> &'static str {
        match ty.kind() {
            ty::Uint(UintTy::U8) => "u8",
            ty::Bool => "bool",
            _ => self.unsupported(format!("type {ty}")),
        }
    }

    fn place(&self, p: &Place<'tcx>) -> usize {
        p.as_local()
            .unwrap_or_else(|| self.unsupported(format!("projection {p:?}")))
            .as_usize()
    }

    fn operand(&mut self, value: &Operand<'tcx>, block: &mut Vec<String>) -> usize {
        match value {
            Operand::Copy(p) | Operand::Move(p) => self.place(p),
            Operand::Constant(c) => {
                let ty = self.ty(c.const_.ty());
                let bits = c
                    .const_
                    .try_eval_bits(self.graph.tcx, ty::TypingEnv::fully_monomorphized())
                    .unwrap_or_else(|| self.unsupported("non-scalar constant"));
                let index = self.types.len();
                self.types.push(ty);
                block.push(format!(r#"["const",{index},{bits}]"#));
                index
            }
            _ => self.unsupported(format!("operand {value:?}")),
        }
    }

    fn assign(&mut self, dst: usize, value: &Rvalue<'tcx>, block: &mut Vec<String>) {
        let code = match value {
            Rvalue::Use(x, ..) | Rvalue::UnaryOp(UnOp::Not, x) => {
                let op = if matches!(value, Rvalue::Use(..)) {
                    "copy"
                } else {
                    "not"
                };
                let src = self.operand(x, block);
                format!(r#"["{op}",{dst},{src}]"#)
            }
            Rvalue::BinaryOp(op, pair) => {
                let op = match op {
                    BinOp::BitXor => "xor",
                    BinOp::BitAnd => "and",
                    BinOp::BitOr => "or",
                    BinOp::Lt => "lt",
                    BinOp::Le => "le",
                    BinOp::Gt => "gt",
                    BinOp::Ge => "ge",
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    BinOp::Add => "add",
                    BinOp::Sub => "sub",
                    _ => self.unsupported(format!("binary operation {op:?}")),
                };
                let a = self.operand(&pair.0, block);
                let b = self.operand(&pair.1, block);
                format!(r#"["{op}",{dst},{a},{b}]"#)
            }
            _ => self.unsupported(format!("rvalue {value:?}")),
        };
        block.push(code);
    }

    fn lower(&mut self) -> String {
        let body = self.body;
        for decl in &body.local_decls {
            self.span = decl.source_info.span;
            self.types.push(self.ty(decl.ty));
        }
        let mut blocks = Vec::new();
        for data in body.basic_blocks.iter() {
            let mut block = vec![];
            for statement in &data.statements {
                self.span = statement.source_info.span;
                match &statement.kind {
                    StatementKind::Assign(pair) => {
                        self.assign(self.place(&pair.0), &pair.1, &mut block)
                    }
                    StatementKind::StorageLive(_)
                    | StatementKind::StorageDead(_)
                    | StatementKind::Nop => (),
                    other => self.unsupported(format!("statement {other:?}")),
                }
            }
            let term = data.terminator();
            self.span = term.source_info.span;
            let code = match &term.kind {
                TerminatorKind::Return => r#"["return",0]"#.to_owned(),
                TerminatorKind::Goto { target, .. } => format!(r#"["jump",{}]"#, target.as_usize()),
                TerminatorKind::SwitchInt { discr, targets } => {
                    let i = self.operand(discr, &mut block);
                    if self.types[i] != "bool" {
                        self.unsupported("non-boolean switch");
                    }
                    format!(
                        r#"["branch",{i},{},{}]"#,
                        targets.target_for_value(1).as_usize(),
                        targets.target_for_value(0).as_usize()
                    )
                }
                TerminatorKind::Call {
                    func,
                    args,
                    destination,
                    target: Some(next),
                    unwind: UnwindAction::Unreachable,
                    ..
                } => {
                    let (id, generic_args) = func
                        .const_fn_def()
                        .unwrap_or_else(|| self.unsupported("indirect call"));
                    if self.graph.tcx.def_kind(id) != DefKind::Fn {
                        self.unsupported(format!("call to {}", self.graph.tcx.def_path_str(id)));
                    }
                    // Restrict polymorphic recursion to the finite primitive
                    // type set. A growing generic type would otherwise make
                    // this traversal unbounded.
                    for arg in generic_args {
                        match arg.kind() {
                            ty::GenericArgKind::Type(ty) => {
                                self.ty(ty);
                            }
                            ty::GenericArgKind::Lifetime(_) => (),
                            _ => self.unsupported("const-generic call"),
                        }
                    }
                    let callee = Instance::new_raw(id, generic_args);
                    self.graph.todo.push(callee);
                    let args = args
                        .iter()
                        .map(|a| self.operand(&a.node, &mut block))
                        .collect::<Vec<_>>();
                    let dst = self.place(destination);
                    let name = self.graph.name(callee);
                    let signature = std::iter::once(dst)
                        .chain(args.iter().copied())
                        .map(|i| self.types[i])
                        .collect();
                    let code = format!(r#"["call",{dst},"{name}",{args:?},{}]"#, next.as_usize());
                    self.graph.calls.push((name, signature, self.span));
                    code
                }
                other => self.unsupported(format!("terminator {other:?}")),
            };
            block.push(code);
            blocks.push(format!("[{}]", block.join(",")));
        }
        format!(
            r#"{{"args":{},"locals":{:?},"blocks":[{}]}}"#,
            body.arg_count,
            self.types,
            blocks.join(",")
        )
    }
}
