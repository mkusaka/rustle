//! Batched path-sensitive forward differentiation through loop backedges.
use super::*;
use cranelift_frontend::Variable;

// Activity may vary by iteration. In particular, a literal accumulator is
// inactive before the first update. A zero seed on an active input is a
// different case: multiplying that seed by infinity should still yield NaN.
// All directions share one activity flag: it tracks dependence on any
// differentiable input, independently of that direction's numerical seed.
#[derive(Clone)]
struct Tangent {
    values: Vec<Value>,
    active: Value,
}

impl Tangent {
    fn add(self, fx: &mut FunctionCx<'_, '_, '_>, rhs: Self) -> Self {
        let mut values = self.values;
        for (x, y) in values.iter_mut().zip(rhs.values) {
            let sum = fx.bcx.ins().fadd(*x, y);
            let left = fx.bcx.ins().select(rhs.active, sum, *x);
            *x = fx.bcx.ins().select(self.active, left, y);
        }
        let active = fx.bcx.ins().bor(self.active, rhs.active);
        Self { values, active }
    }
}

// Nodes in the graph for one block start with its incoming float locals.
// Compute each differential from its active parents only. At the boundary
// all inactive tangents are canonicalized to +0.
fn propagate(
    fx: &mut FunctionCx<'_, '_, '_>, graph: &Graph, slopes: &mut Vec<Tangent>, zero: Value,
) {
    for node in &graph.0[slopes.len()..] {
        let mut sum: Option<Tangent> = None;
        for (index, weight) in node.parents.into_iter().flatten() {
            let parent = &slopes[index];
            let values = parent.values.iter().map(|&d| weight.apply(fx, d)).collect();
            let term = Tangent { values, active: parent.active };
            sum = Some(match sum {
                Some(lhs) => lhs.add(fx, term),
                None => term,
            });
        }
        let mut d = sum.expect("a non-input graph node has a parent");
        for value in &mut d.values {
            let quotient = divide(fx, *value, node.divisor);
            *value = fx.bcx.ins().select(d.active, quotient, zero);
        }
        slopes.push(d);
    }
}

struct Slot {
    primal: Variable,
    tangents: Vec<Variable>,
    active: Variable,
}

impl Slot {
    fn store(&self, fx: &mut FunctionCx<'_, '_, '_>, x: Value, dx: &Tangent) {
        fx.bcx.def_var(self.primal, x);
        for (&var, &value) in self.tangents.iter().zip(&dx.values) {
            fx.bcx.def_var(var, value);
        }
        fx.bcx.def_var(self.active, dx.active);
    }
}

pub(super) fn lower<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    body: &Body<'tcx>,
    ty: Ty<'tcx>,
    inputs: Vec<ScalarValue>,
    expansion: &mut Expansion,
    output: &Output<'tcx>,
    span: Span,
) {
    let tcx = fx.tcx;
    let fail = |why: &str| -> ! {
        tcx.dcx().span_fatal(span, format!("unsupported Rustle autodiff: {why}"))
    };
    let (float_ty, bits) = if ty == tcx.types.f32 { (types::F32, types::I32) } else { (types::F64, types::I64) };
    let bits_zero = fx.bcx.ins().iconst(bits, 0);
    let width = output.directions.len();
    let zero = codegen_bitcast(fx, float_ty, bits_zero);
    let inactive = Tangent {
        values: vec![zero; width],
        active: fx.bcx.ins().iconst(types::I8, 0),
    };
    let active = fx.bcx.ins().iconst(types::I8, 1);
    let integers = counters::places(fx, body, &inputs);
    let mut floats = Vec::new();
    let mut bools = Vec::new();
    for (local, decl) in body.local_decls.iter_enumerated() {
        if decl.ty == ty {
            let slot = Slot {
                primal: fx.bcx.declare_var(float_ty),
                tangents: (0..width).map(|_| fx.bcx.declare_var(float_ty)).collect(),
                active: fx.bcx.declare_var(types::I8),
            };
            let input = local.index().checked_sub(1).and_then(|i| inputs.get(i));
            let x = input.map_or(zero, |v| v.0);
            if let Some(i) = input.and_then(|v| v.1) {
                let values = output.directions.iter().map(|lane| lane[i]).collect();
                slot.store(fx, x, &Tangent { values, active });
            } else {
                slot.store(fx, x, &inactive);
            }
            floats.push((local.index(), slot));
        } else if decl.ty == tcx.types.bool {
            let var = fx.bcx.declare_var(types::I8);
            fx.bcx.def_var(var, inactive.active);
            bools.push((local.index(), var));
        }
    }
    // Each MIR block is emitted once. Cranelift constructs block arguments
    // for loop-carried variables when the outer function seals its blocks.
    let blocks: Vec<_> = body.basic_blocks.iter().map(|_| fx.bcx.create_block()).collect();
    let done = fx.bcx.create_block();
    fx.bcx.ins().jump(blocks[mir::START_BLOCK.index()], &[]);
    let mut returned = false;
    for (bb, data) in body.basic_blocks.iter_enumerated() {
        fx.bcx.switch_to_block(blocks[bb.index()]);
        let mut locals = vec![None; body.local_decls.len()];
        let mut predicates = vec![None; body.local_decls.len()];
        let mut slopes = Vec::with_capacity(floats.len());
        expansion.graph.0.clear();
        for &(i, ref slot) in &floats {
            locals[i] = Some(expansion.graph.input(fx.bcx.use_var(slot.primal)));
            slopes.push(Tangent {
                values: slot.tangents.iter().map(|&var| fx.bcx.use_var(var)).collect(),
                active: fx.bcx.use_var(slot.active),
            });
        }
        for &(i, var) in &bools {
            predicates[i] = Some(fx.bcx.use_var(var));
        }
        block_effects(fx, body, bb, ty, expansion, &mut locals, &mut predicates, &integers, span);
        propagate(fx, &expansion.graph, &mut slopes, zero);
        for (index, &(i, ref slot)) in floats.iter().enumerate() {
            let x = locals[i].unwrap();
            if x.1 != Some(index) {
                slot.store(fx, x.0, x.1.map_or(&inactive, |node| &slopes[node]));
            }
        }
        for &(i, var) in &bools {
            fx.bcx.def_var(var, predicates[i].unwrap());
        }
        match &data.terminator().kind {
            TerminatorKind::Return => {
                let x = locals[mir::RETURN_PLACE.index()].unwrap();
                let dx = x.1.map_or(&inactive, |node| &slopes[node]);
                let mut values = Vec::with_capacity(width + usize::from(output.keep_primal));
                if output.keep_primal {
                    values.push(x.0);
                }
                values.extend_from_slice(&dx.values);
                write_result(fx, output, values);
                fx.bcx.ins().jump(done, &[]);
                returned = true;
            }
            TerminatorKind::Goto { target, .. } | TerminatorKind::Call { target: Some(target), .. } => {
                fx.bcx.ins().jump(blocks[target.index()], &[]);
            }
            TerminatorKind::Assert { target, .. } => {
                counters::assert_update(fx, &integers, &predicates, data.terminator(), blocks[target.index()]);
            }
            TerminatorKind::SwitchInt { discr, targets } => {
                let Some(p) = discr.place() else { fail("expected a boolean loop condition") };
                if !p.projection.is_empty() {
                    fail("expected a boolean loop local");
                }
                let cond = predicates[p.local.index()].unwrap_or_else(|| fail("expected float comparison"));
                let yes = blocks[targets.target_for_value(1).index()];
                let no = blocks[targets.target_for_value(0).index()];
                fx.bcx.ins().brif(cond, yes, &[], no, &[]);
            }
            _ => fail("unsupported loop control flow"),
        }
    }
    if !returned {
        fail("loop without a return");
    }
    fx.bcx.switch_to_block(done);
}
