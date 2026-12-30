//! Path-sensitive differentiation through loop backedges.
use super::*;
use cranelift_frontend::Variable;

// Activity may vary by iteration. In particular, a literal accumulator is
// inactive before the first update. A zero seed on an active input is a
// different case: multiplying that seed by infinity should still yield NaN.
// A forward batch shares one activity flag. For a transposed Jacobian,
// each independent partial must track its own structural activity.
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
            let active = match weight.gate() {
                Some((enabled, _)) => fx.bcx.ins().band(parent.active, enabled),
                None => parent.active,
            };
            let term = Tangent { values, active };
            sum = Some(match sum {
                Some(lhs) => lhs.add(fx, term),
                None => term,
            });
        }
        let mut d = sum.expect("a non-input graph node has a parent");
        for value in &mut d.values {
            let quotient = Differential::seed(*value).divide(fx, node.divisor).value;
            *value = fx.bcx.ins().select(d.active, quotient, zero);
        }
        slopes.push(d);
    }
}

struct Slot {
    primal: Variable,
    channels: Vec<Channel>,
}

struct Channel {
    tangents: Vec<Variable>,
    active: Variable,
}

impl Channel {
    fn store(&self, fx: &mut FunctionCx<'_, '_, '_>, dx: &Tangent) {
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
    // For a scalar-output loop compute J^T seed from one independent
    // partial per Active argument. This keeps runtime storage independent
    // of iteration count, with no replay of the primal or its branches.
    let reverse = output.seed.is_some();
    // The mutable input also owns a Jacobian column, in graph order.
    // Its adjoint replaces its shadow instead of appearing in the return.
    let groups = if reverse { output.gradients.len() + usize::from(output.memory.is_some()) } else { 1 };
    let width = if reverse { 1 } else { output.directions.len() };
    let one = if reverse {
        let raw = if ty == tcx.types.f32 { 1.0f32.to_bits() as i64 } else { 1.0f64.to_bits() as i64 };
        let encoded = fx.bcx.ins().iconst(bits, raw);
        Some(codegen_bitcast(fx, float_ty, encoded))
    } else {
        None
    };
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
        if decl.ty == ty || expansion.destination == Some(local) {
            let slot = Slot {
                primal: fx.bcx.declare_var(float_ty),
                channels: (0..groups).map(|_| Channel {
                    tangents: (0..width).map(|_| fx.bcx.declare_var(float_ty)).collect(),
                    active: fx.bcx.declare_var(types::I8),
                }).collect(),
            };
            let input = local.index().checked_sub(1).and_then(|i| inputs.get(i));
            let x = input.map_or(zero, |v| v.0);
            fx.bcx.def_var(slot.primal, x);
            for (k, channel) in slot.channels.iter().enumerate() {
                let Some(i) = input.and_then(|v| v.1) else {
                    channel.store(fx, &inactive);
                    continue;
                };
                if let Some(unit) = one {
                    if k == i {
                        channel.store(fx, &Tangent { values: vec![unit], active });
                    } else {
                        channel.store(fx, &inactive);
                    }
                } else {
                    let values = output.directions.iter().map(|lane| lane[i]).collect();
                    channel.store(fx, &Tangent { values, active });
                }
            }
            floats.push((local.index(), slot));
        } else if decl.ty == tcx.types.bool {
            let var = fx.bcx.declare_var(types::I8);
            let input = local.index().checked_sub(1).and_then(|i| inputs.get(i));
            fx.bcx.def_var(var, input.map_or(inactive.active, |v| v.0));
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
        let mut slopes: Vec<Vec<Tangent>> =
            (0..groups).map(|_| Vec::with_capacity(floats.len())).collect();
        expansion.graph.0.clear();
        for &(i, ref slot) in &floats {
            locals[i] = Some(expansion.graph.input(fx.bcx.use_var(slot.primal)));
            for (channel, values) in slot.channels.iter().zip(&mut slopes) {
                values.push(Tangent {
                    values: channel.tangents.iter().map(|&var| fx.bcx.use_var(var)).collect(),
                    active: fx.bcx.use_var(channel.active),
                });
            }
        }
        for &(i, var) in &bools {
            predicates[i] = Some(fx.bcx.use_var(var));
        }
        if let Some(call) = block_effects(
            fx, body, bb, ty, expansion, &mut locals, &mut predicates, &integers, Some(output), span,
        ) {
            let result = evaluate(fx, call.callee, ty, call.arguments, expansion, span, None, call.body)
                .unwrap_or_else(|| fail("missing scalar callee result"));
            if body.local_decls[call.destination].ty == fx.tcx.types.bool {
                predicates[call.destination.index()] = Some(result.0);
            } else {
                locals[call.destination.index()] = Some(result);
            }
        }
        for partial in &mut slopes {
            propagate(fx, &expansion.graph, partial, zero);
        }
        for (index, &(i, ref slot)) in floats.iter().enumerate() {
            let x = locals[i].unwrap();
            if x.1 != Some(index) {
                fx.bcx.def_var(slot.primal, x.0);
                for (channel, partial) in slot.channels.iter().zip(&slopes) {
                    channel.store(fx, x.1.map_or(&inactive, |node| &partial[node]));
                }
            }
        }
        for &(i, var) in &bools {
            fx.bcx.def_var(var, predicates[i].unwrap());
        }
        match &data.terminator().kind {
            TerminatorKind::Return => {
                // A unit-returning loop has just one result: the final
                // stored value. Its incoming shadow is already output.seed.
                let stored = body.local_decls[mir::RETURN_PLACE].ty.is_unit();
                let result = if stored { expansion.destination.unwrap() } else { mir::RETURN_PLACE };
                let x = locals[result.index()].unwrap();
                let mut values = Vec::with_capacity(groups * width + usize::from(output.keep_primal));
                if output.keep_primal {
                    values.push(x.0);
                }
                let update = expansion.destination.filter(|_| !stored).map(|dst| locals[dst.index()].unwrap());
                if let Some((place, _, _)) = output.memory {
                    place.write_cvalue(fx, CValue::by_val(update.unwrap_or(x).0, place.layout()));
                }
                for (column, partial) in slopes.iter().enumerate() {
                    let dx = x.1.map_or(&inactive, |node| &partial[node]);
                    if let Some(seed) = output.seed {
                        let scaled = fx.bcx.ins().fmul(dx.values[0], seed);
                        if let Some((_, original, shadow_seed)) = output.memory {
                            // Gate each partial independently. A disconnected
                            // output must not introduce a NaN from its seed.
                            let mut sum = Some(Differential { value: scaled, gate: Some((dx.active, zero)) });
                            if let Some(final_value) = update {
                                let dy = final_value.1.map_or(&inactive, |node| &partial[node]);
                                let extra = fx.bcx.ins().fmul(dy.values[0], shadow_seed);
                                Differential { value: extra, gate: Some((dy.active, zero)) }
                                    .accumulate(fx, &mut sum);
                            }
                            let value = sum.unwrap().value(fx);
                            if original.1 == Some(column) {
                                let shadow = output.shadows[0].1;
                                shadow.write_cvalue(fx, CValue::by_val(value, shadow.layout()));
                            } else {
                                values.push(value);
                            }
                        } else {
                            values.push(fx.bcx.ins().select(dx.active, scaled, zero));
                        }
                    } else {
                        values.extend_from_slice(&dx.values);
                    }
                }
                if let Some(final_value) = update && !reverse {
                    // Forward scalar updates carry all lanes in one group.
                    // On a zero-trip path these still hold the input seeds.
                    let dx = final_value.1.map_or(&inactive, |node| &slopes[0][node]);
                    let memory = &output.forward_memory;
                    assert_eq!(memory.len(), 1 + dx.values.len());
                    for (&slot, value) in memory.iter().zip(
                        std::iter::once(final_value.0).chain(dx.values.iter().copied()))
                    {
                        slot.write_cvalue(fx, CValue::by_val(value, slot.layout()));
                    }
                    write_return(fx, output, values);
                } else {
                    write_result(fx, output, values);
                }
                fx.bcx.ins().jump(done, &[]);
                returned = true;
            }
            TerminatorKind::Goto { target, .. } | TerminatorKind::Call { target: Some(target), .. } => {
                fx.bcx.ins().jump(blocks[target.index()], &[]);
            }
            TerminatorKind::Assert { target, .. } => {
                let pending = pending_store(expansion, &locals, Some(output));
                counters::assert_update(fx, body, &integers, &predicates, data.terminator(),
                                        blocks[target.index()], pending);
            }
            TerminatorKind::SwitchInt { discr, targets } => {
                let Some(p) = discr.place() else { fail("expected a boolean loop condition") };
                if !p.projection.is_empty() {
                    fail("expected a boolean loop local");
                }
                // SimplifyComparisonIntegral can replace a comparison
                // against a literal with a direct SwitchInt at MIR opt 2.
                if let Some(slot) = integers[p.local.index()]
                    && counters::integer(slot.layout().ty)
                {
                    let value = slot.to_cvalue(fx).load_scalar(fx);
                    let mut switch = cranelift_frontend::Switch::new();
                    for (case, target) in targets.iter() {
                        switch.set_entry(case, blocks[target.index()]);
                    }
                    switch.emit(&mut fx.bcx, value, blocks[targets.otherwise().index()]);
                    continue;
                }
                let cond = predicates[p.local.index()].unwrap_or_else(|| fail("expected a loop comparison"));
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
