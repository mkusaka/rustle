//! Batched forward and scalar reverse differentiation for scalar float MIR.
mod arrays;
mod counters;
mod loops;
mod reductions;
mod stores;
mod hessian;

use crate::prelude::*;
use rustc_ast::expand::autodiff_attrs::DiffActivity;
use rustc_attr_ir::find_attr;
use rustc_middle::mir::interpret::{GlobalAlloc, Scalar as InterpScalar};
use rustc_middle::ty::adjustment::PointerCoercion;

// A trait method can appear in the wrapper as a trait declaration while
// the generated derivative attributes and body belong to its concrete impl.
fn resolve_item<'tcx>(fx: &FunctionCx<'_, '_, 'tcx>, item: Ty<'tcx>) -> Option<Instance<'tcx>> {
    use rustc_middle::ty::layout::HasTypingEnv as _;
    let ty::FnDef(id, args) = *item.kind() else { return None };
    let instance = Instance::try_resolve(fx.tcx, fx.typing_env(), id, args.no_bound_vars()?).ok()??;
    match instance.def {
        InstanceKind::Item(_) => Some(instance),
        _ => None,
    }
}

// The macro casts the primal function item to a function pointer. MIR may
// fold that cast to a pointer constant. Never guess a dynamic target.
fn primal<'tcx>(fx: &FunctionCx<'_, '_, 'tcx>, source: &Operand<'tcx>) -> Option<Instance<'tcx>> {
    use mir::visit::{PlaceContext, VisitPlacesWith, Visitor};
    if !matches!(source.ty(fx.mir, fx.tcx).kind(), ty::FnPtr(..)) {
        return None;
    }
    if let Some(c) = source.constant() {
        let (value, _) = crate::constant::eval_mir_constant(fx, c);
        let ConstValue::Scalar(InterpScalar::Ptr(ptr, _)) = value else { return None };
        let (prov, offset) = ptr.prov_and_relative_offset();
        let GlobalAlloc::Function { instance, .. } = fx.tcx.global_alloc(prov.alloc_id()) else {
            return None;
        };
        return (offset.bytes() == 0 && matches!(instance.def, InstanceKind::Item(_))).then_some(instance);
    }
    let place = source.place()?;
    if !place.projection.is_empty() || place.local.index() <= fx.mir.arg_count {
        return None;
    }
    // A direct intrinsic call can pass a mutable local. Looking only at
    // Assign statements misses call destinations, asm and pointer writes.
    let mut writes = 0usize;
    let mut borrowed = false;
    VisitPlacesWith(|p: Place<'tcx>, context: PlaceContext| {
        if p.local == place.local {
            borrowed |= context.is_borrow() || context.is_address_of();
            writes += usize::from(context.is_mutating_use());
        }
    }).visit_body(fx.mir);
    if writes == 0 || borrowed {
        return None;
    }
    // MIR inlining can duplicate the same reification across match
    // arms. Require every write to be a direct assignment resolving to
    // the exact same instance, including its generic arguments.
    let mut assignments = 0;
    let mut result = None;
    for block in fx.mir.basic_blocks.iter() {
        for stmt in &block.statements {
            let StatementKind::Assign(assign) = &stmt.kind else { continue };
            if assign.0.local != place.local {
                continue;
            }
            if !assign.0.projection.is_empty() { return None; }
            assignments += 1;
            let id = match &assign.1 {
                Rvalue::Cast(CastKind::PointerCoercion(PointerCoercion::ReifyFnPointer(_), _),
                             operand, _) => {
                    let ty = fx.monomorphize(operand.ty(fx.mir, fx.tcx));
                    resolve_item(fx, ty)?
                }
                Rvalue::Use(x, _) if x.constant().is_some() => primal(fx, x)?,
                _ => return None,
            };
            if result.replace(id).is_some_and(|previous| previous != id) {
                return None;
            }
        }
    }
    if assignments != writes { return None; }
    result
}

// A scalar has a primal CLIF value and, only if structurally active, an
// index into the derivative graph. No graph or tape escapes codegen.
#[derive(Clone, Copy)]
struct ScalarValue(Value, Option<usize>);

#[derive(Clone, Copy)]
enum Weight {
    Unit,
    FloatCast,
    Neg,
    Product(Value),
    FusedProduct(Value),
    Midpoint(Value),
    Polar { factor: Value, coordinate: Value, scale: Value, angular: bool },
    SquaredQuotient { divisor: Value, negate: bool },
    FixedNumerator { numerator: Value, divisor: Value, quotient: Value },
    Exponential { first: Value, repeat: Value },
    SquaredProduct(Value),
    NegativeProduct(Value),
    JointDivisor { numerator: Value, divisor: Value, quotient: Value },
    Logarithm { x: Value, factor: Value, ln_base: Value },
    Power { factor: Value, nonzero: Value, zero: Value, base: (Value, Value) },
    PowerExponent { first: Value, repeat: Value, enabled: Value, zero: Value },
    CopySign { negate: Value },
    Selected { enabled: Value, zero: Value },
}

// Use the same half/quad conversions and runtime operations as ordinary
// Rust arithmetic, including the rounding of intermediate derivatives.
fn arithmetic(fx: &mut FunctionCx<'_, '_, '_>, op: BinOp, a: Value, b: Value) -> Value {
    let format = match fx.bcx.func.dfg.value_type(a) {
        types::F16 => FloatTy::F16,
        types::F128 => FloatTy::F128,
        _ => return match op {
            BinOp::Add => fx.bcx.ins().fadd(a, b),
            BinOp::Sub => fx.bcx.ins().fsub(a, b),
            BinOp::Mul => fx.bcx.ins().fmul(a, b),
            BinOp::Div => fx.bcx.ins().fdiv(a, b),
            _ => unreachable!(),
        },
    };
    let layout = fx.layout_of(Ty::new_float(fx.tcx, format));
    crate::num::codegen_binop(fx, op, CValue::by_val(a, layout), CValue::by_val(b, layout)).load_scalar(fx)
}

fn negate_float(fx: &mut FunctionCx<'_, '_, '_>, value: Value) -> Value {
    match fx.bcx.func.dfg.value_type(value) {
        types::F16 => crate::codegen_f16_f128::neg_f16(fx, value),
        types::F128 => crate::codegen_f16_f128::neg_f128(fx, value),
        _ => fx.bcx.ins().fneg(value),
    }
}

impl Weight {
    fn gate(self) -> Option<(Value, Value)> {
        match self {
            Self::Selected { enabled, zero } | Self::Power { nonzero: enabled, zero, .. }
            | Self::PowerExponent { enabled, zero, .. } =>
                Some((enabled, zero)),
            _ => None,
        }
    }

    fn apply(self, fx: &mut FunctionCx<'_, '_, '_>, d: Value) -> Value {
        match self {
            Self::Unit => d,
            // The forward tangent follows the cast. The reverse adjoint
            // crosses the same edge in the opposite direction.
            Self::FloatCast => convert_float(fx, d),
            Self::Neg => negate_float(fx, d),
            Self::Product(v) | Self::FusedProduct(v) | Self::Midpoint(v) => arithmetic(fx, BinOp::Mul, d, v),
            Self::Polar { factor, coordinate, scale, angular } => {
                let single = fx.bcx.func.dfg.value_type(scale) == types::F32;
                let smallest = if single { fx.bcx.ins().f32const(f32::MIN_POSITIVE) }
                    else { fx.bcx.ins().f64const(f64::MIN_POSITIVE) };
                let infinity = if single { fx.bcx.ins().f32const(f32::INFINITY) }
                    else { fx.bcx.ins().f64const(f64::INFINITY) };
                let one = if single { fx.bcx.ins().f32const(1.) }
                    else { fx.bcx.ins().f64const(1.) };
                let ratio = fx.bcx.ins().fdiv(d, scale);
                let direct = if angular {
                    // Divide first for a subnormal seed near the origin.
                    // If the ratio overflows, multiply first instead.
                    let magnitude = fx.bcx.ins().fabs(ratio);
                    let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, infinity);
                    let scaled = fx.bcx.ins().fmul(ratio, factor);
                    let product = fx.bcx.ins().fmul(d, factor);
                    let fallback = fx.bcx.ins().fdiv(product, scale);
                    fx.bcx.ins().select(finite, scaled, fallback)
                } else {
                    fx.bcx.ins().fmul(d, factor)
                };
                // For widely separated magnitudes the smaller normalized
                // coordinate may already have rounded to zero. Here the
                // normalized sum of squares rounds to exactly one. Divide
                // the larger operand by the scale before multiplying.
                let magnitude = fx.bcx.ins().fabs(factor);
                let tiny = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, smallest);
                let large = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, scale, one);
                let retry = fx.bcx.ins().band(tiny, large);
                let abs_coord = fx.bcx.ins().fabs(coordinate);
                let abs_seed = fx.bcx.ins().fabs(d);
                let seed_larger = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, abs_seed, abs_coord);
                let retry = fx.bcx.ins().band(retry, seed_larger);
                let alternate = fx.bcx.ins().fmul(ratio, coordinate);
                let alternate = if angular { fx.bcx.ins().fdiv(alternate, scale) } else { alternate };
                fx.bcx.ins().select(retry, alternate, direct)
            }
            Self::FixedNumerator { numerator, divisor, quotient } => {
                // The derivative is -d*a/b². Scale both operands before
                // multiplying to avoid overflowing the product. If either
                // ratio leaves the normal range, multiply first instead.
                let single = fx.bcx.func.dfg.value_type(divisor) == types::F32;
                let minimum = if single { fx.bcx.ins().f32const(f32::MIN_POSITIVE) }
                    else { fx.bcx.ins().f64const(f64::MIN_POSITIVE) };
                let infinity = if single { fx.bcx.ins().f32const(f32::INFINITY) }
                    else { fx.bcx.ins().f64const(f64::INFINITY) };
                let normal = |fx: &mut FunctionCx<'_, '_, '_>, value| {
                    let abs = fx.bcx.ins().fabs(value);
                    let large = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, abs, minimum);
                    let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, abs, infinity);
                    fx.bcx.ins().band(large, finite)
                };
                let ratio = fx.bcx.ins().fdiv(d, divisor);
                let ordinary = fx.bcx.ins().fmul(quotient, ratio);
                let a = normal(fx, quotient);
                let b = normal(fx, ratio);
                let regular = fx.bcx.ins().band(a, b);
                let product = fx.bcx.ins().fmul(d, numerator);
                // Avoid a product that overflowed or one whose subnormal
                // rounding would be magnified by division. An actual zero
                // input remains safe to use.
                let zero = if single { fx.bcx.ins().f32const(0.) } else { fx.bcx.ins().f64const(0.) };
                let zero_seed = fx.bcx.ins().fcmp(FloatCC::Equal, d, zero);
                let zero_numerator = fx.bcx.ins().fcmp(FloatCC::Equal, numerator, zero);
                let has_zero = fx.bcx.ins().bor(zero_seed, zero_numerator);
                let one = if single { fx.bcx.ins().f32const(1.) } else { fx.bcx.ins().f64const(1.) };
                let abs_b = fx.bcx.ins().fabs(divisor);
                let shrinking = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, abs_b, one);
                let abs_p = fx.bcx.ins().fabs(product);
                let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, abs_p, infinity);
                let large = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, abs_p, minimum);
                let accurate = fx.bcx.ins().bor(large, shrinking);
                let safe = fx.bcx.ins().band(accurate, finite);
                let safe = fx.bcx.ins().bor(safe, has_zero);
                let retry = fx.bcx.ins().band_not(safe, regular);
                let first = fx.bcx.ins().fdiv(product, divisor);
                let alternate = fx.bcx.ins().fdiv(first, divisor);
                let value = fx.bcx.ins().select(retry, alternate, ordinary);
                fx.bcx.ins().fneg(value)
            }
            Self::SquaredQuotient { divisor, negate } => {
                let partial = fx.bcx.ins().fdiv(d, divisor);
                let value = fx.bcx.ins().fdiv(partial, divisor);
                if negate { fx.bcx.ins().fneg(value) } else { value }
            }
            Self::Exponential { first, repeat } => {
                let mut value = fx.bcx.ins().fmul(d, first);
                for _ in 0..3 {
                    value = fx.bcx.ins().fmul(value, repeat);
                }
                value
            }
            Self::SquaredProduct(v) => {
                // Apply the seed before squaring a small factor. Squaring
                // first can underflow even when the final result is normal.
                let partial = fx.bcx.ins().fmul(d, v);
                fx.bcx.ins().fmul(partial, v)
            }
            Self::Power { factor, base: (x, n), .. } => power_seed(fx, d, factor, x, n),
            Self::PowerExponent { first, repeat, .. } => Self::Exponential { first, repeat }.apply(fx, d),
            Self::Selected { .. } => d,
            Self::CopySign { negate } => {
                let negative = negate_float(fx, d);
                fx.bcx.ins().select(negate, negative, d)
            }
            Self::Logarithm { x, factor, ln_base } => {
                // d/x can overflow before log10's factor reduces it, or
                // round a subnormal to zero before log2's factor grows it.
                // Scale the numerator when d/x overflows. For a subnormal
                // ratio, scale the denominator unless that would overflow.
                let single = fx.bcx.func.dfg.value_type(x) == types::F32;
                let smallest = if single { fx.bcx.ins().f32const(f32::MIN_POSITIVE) }
                    else { fx.bcx.ins().f64const(f64::MIN_POSITIVE) };
                let infinity = if single { fx.bcx.ins().f32const(f32::INFINITY) }
                    else { fx.bcx.ins().f64const(f64::INFINITY) };
                let ratio = fx.bcx.ins().fdiv(d, x);
                let magnitude = fx.bcx.ins().fabs(ratio);
                let tiny = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, smallest);
                let huge = fx.bcx.ins().fcmp(FloatCC::Equal, magnitude, infinity);
                let direct = fx.bcx.ins().fmul(ratio, factor);
                let numerator = fx.bcx.ins().fmul(d, factor);
                let denominator = fx.bcx.ins().fmul(x, ln_base);
                let abs = fx.bcx.ins().fabs(denominator);
                let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, abs, infinity);
                let rescale = fx.bcx.ins().band(tiny, finite);
                let top = fx.bcx.ins().select(rescale, d, numerator);
                let bottom = fx.bcx.ins().select(rescale, denominator, x);
                let scaled = fx.bcx.ins().fdiv(top, bottom);
                let abs_x = fx.bcx.ins().fabs(x);
                let finite_x = fx.bcx.ins().fcmp(FloatCC::LessThan, abs_x, infinity);
                // At +/-0 keep the direct quotient's infinity even for
                // a seed so small that scaling would round it to zero.
                let abs_d = fx.bcx.ins().fabs(d);
                let normal_seed = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, abs_d, smallest);
                let overflow = fx.bcx.ins().band(huge, normal_seed);
                let underflow = fx.bcx.ins().band(tiny, finite_x);
                let adjust = fx.bcx.ins().bor(underflow, overflow);
                fx.bcx.ins().select(adjust, scaled, direct)
            }
            Self::NegativeProduct(v) | Self::JointDivisor { quotient: v, .. } => {
                let product = arithmetic(fx, BinOp::Mul, d, v);
                negate_float(fx, product)
            }
        }
    }
}

type Edge = Option<(usize, Weight)>;

impl Node {
    fn forward_sum(
        self, fx: &mut FunctionCx<'_, '_, '_>, ordinary: Value,
        input: impl Fn(usize) -> Option<Differential>,
    ) -> Value {
        // Select the safe averaging order for the tangents independently
        // of the magnitudes of the primal arguments. The default sum
        // of half contributions avoids overflow of the unscaled sum.
        if let [Some((left, Weight::Midpoint(half))), Some((right, Weight::Midpoint(_)))]
            = self.parents
            && let (Some(a), Some(b)) = (input(left), input(right))
        {
            let sum = fx.bcx.ins().fadd(a.value, b.value);
            let magnitude = fx.bcx.ins().fabs(sum);
            let infinity = if fx.bcx.func.dfg.value_type(sum) == types::F32 {
                fx.bcx.ins().f32const(f32::INFINITY)
            } else { fx.bcx.ins().f64const(f64::INFINITY) };
            let mut safe = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, infinity);
            for (enabled, _) in [a.gate, b.gate].into_iter().flatten() {
                safe = fx.bcx.ins().band(safe, enabled);
            }
            let combined = fx.bcx.ins().fmul(sum, half);
            return fx.bcx.ins().select(safe, combined, ordinary);
        }
        // With one inactive multiplier, a fused multiply-add has an
        // equally simple fused tangent. Preserve the masked result when
        // either input was inactive on the actual path.
        if let [Some((left, Weight::FusedProduct(factor))), Some((right, Weight::Unit))]
            = self.parents
            && let (Some(a), Some(c)) = (input(left), input(right))
        {
            let mut value = fx.bcx.ins().fma(a.value, factor, c.value);
            for (enabled, _) in [a.gate, c.gate].into_iter().flatten() {
                value = fx.bcx.ins().select(enabled, value, ordinary);
            }
            return value;
        }
        // Keep the ordinary (da - q*db)/b for cancellation, including
        // da == db with a == b close to zero. If the numerator overflowed
        // or q*db lost precision before division, scale each term separately.
        let [Some((left, _)), Some((right, Weight::JointDivisor { numerator, divisor, quotient }))]
            = self.parents else { return ordinary };
        let Some(db) = input(right) else { return ordinary };
        let ty = fx.bcx.func.dfg.value_type(divisor);
        let (zero, minimum, infinity) = if ty == types::F32 {
            (fx.bcx.ins().f32const(0.), fx.bcx.ins().f32const(f32::MIN_POSITIVE), fx.bcx.ins().f32const(f32::INFINITY))
        } else {
            (fx.bcx.ins().f64const(0.), fx.bcx.ins().f64const(f64::MIN_POSITIVE), fx.bcx.ins().f64const(f64::INFINITY))
        };
        let abs = fx.bcx.ins().fabs(ordinary);
        let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, abs, infinity);
        let exceptional = fx.bcx.ins().icmp_imm_u(IntCC::Equal, finite, 0);
        let product = fx.bcx.ins().fmul(quotient, db.value);
        let magnitude = fx.bcx.ins().fabs(product);
        let tiny = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, minimum);
        let seed = fx.bcx.ins().fcmp(FloatCC::NotEqual, db.value, zero);
        let nonzero = fx.bcx.ins().fcmp(FloatCC::NotEqual, numerator, zero);
        let nonzero = fx.bcx.ins().band(seed, nonzero);
        let loss = fx.bcx.ins().band(tiny, nonzero);
        let retry = fx.bcx.ins().bor(exceptional, loss);
        let retry = if let Some((enabled, _)) = db.gate {
            fx.bcx.ins().band(enabled, retry)
        } else { retry };
        let slow = fx.bcx.create_block();
        let join = fx.bcx.create_block();
        let result = fx.bcx.append_block_param(join, ty);
        fx.bcx.ins().brif(retry, slow, &[], join, &[ordinary.into()]);
        fx.bcx.switch_to_block(slow);
        let weight = Weight::FixedNumerator { numerator, divisor, quotient };
        let second = weight.apply(fx, db.value);
        let alternate = if let Some(da) = input(left) {
            let first = fx.bcx.ins().fdiv(da.value, divisor);
            let sum = fx.bcx.ins().fadd(first, second);
            if let Some((enabled, _)) = da.gate {
                fx.bcx.ins().select(enabled, sum, second)
            } else { sum }
        } else { second };
        fx.bcx.ins().jump(join, &[alternate.into()]);
        fx.bcx.switch_to_block(join);
        result
    }
}

#[derive(Clone, Copy)]
struct Node {
    parents: [Edge; 2],
    divisor: Option<Value>,
    derivative: Option<Differential>,
}

#[derive(Clone, Default)]
struct Graph(Vec<Node>, Vec<IndirectInput>);

// An indirect load creates an input only along the path that performed the
// load. Snapshot the shadow addresses together with the graph on a split.
#[derive(Clone)]
struct IndirectInput {
    node: usize,
    // A selected float field may have a different precision from
    // the output. Use its own layout for every shadow load and store.
    format: FloatTy,
    shadows: Vec<Value>,
}

// A disabled edge remains inactive through *every* upstream operation.
// Replacing its seed with zero would let a later 0 * infinity or 0 / 0
// contaminate the gradient. A user-supplied zero seed is still active.
#[derive(Clone, Copy)]
struct Differential {
    value: Value,
    // A dynamic activity predicate and a zero of the derivative's type.
    // An unconditional path needs no additional instructions.
    gate: Option<(Value, Value)>,
}

impl Differential {
    fn seed(value: Value) -> Self {
        Self { value, gate: None }
    }

    fn value(self, fx: &mut FunctionCx<'_, '_, '_>) -> Value {
        match self.gate {
            Some((enabled, zero)) => fx.bcx.ins().select(enabled, self.value, zero),
            None => self.value,
        }
    }

    fn add_to_shadow<'tcx>(self, fx: &mut FunctionCx<'_, '_, 'tcx>, shadow: CPlace<'tcx>) {
        let old = shadow.to_cvalue(fx).load_scalar(fx);
        let value = arithmetic(fx, BinOp::Add, old, self.value);
        let value = match self.gate {
            Some((enabled, _)) => fx.bcx.ins().select(enabled, value, old),
            None => value,
        };
        shadow.write_cvalue(fx, CValue::by_val(value, shadow.layout()));
    }

    fn divide(self, fx: &mut FunctionCx<'_, '_, '_>, divisor: Option<Value>) -> Self {
        match divisor {
            Some(v) => Self { value: arithmetic(fx, BinOp::Div, self.value, v), ..self },
            None => self,
        }
    }

    fn apply(self, fx: &mut FunctionCx<'_, '_, '_>, weight: Weight) -> Self {
        let gate = match (self.gate, weight.gate()) {
            (Some((a, zero)), Some((b, _))) => Some((fx.bcx.ins().band(a, b), zero)),
            (gate, None) | (None, gate) => gate,
        };
        // The disabled value must have the same type as the tangent,
        // including when traversing a precision cast in reverse.
        let gate = match (weight, gate) {
            (Weight::FloatCast, Some((enabled, zero))) => Some((enabled, convert_float(fx, zero))),
            _ => gate,
        };
        Self { value: weight.apply(fx, self.value), gate }
    }

    fn accumulate(self, fx: &mut FunctionCx<'_, '_, '_>, dst: &mut Option<Self>) {
        let Some(old) = *dst else {
            *dst = Some(self);
            return;
        };
        let mut value = arithmetic(fx, BinOp::Add, old.value, self.value);
        if let Some((enabled, _)) = self.gate {
            value = fx.bcx.ins().select(enabled, value, old.value);
        }
        if let Some((enabled, _)) = old.gate {
            value = fx.bcx.ins().select(enabled, value, self.value);
        }
        let gate = match (old.gate, self.gate) {
            (Some((a, zero)), Some((b, _))) => Some((fx.bcx.ins().bor(a, b), zero)),
            _ => None,
        };
        *dst = Some(Self { value, gate });
    }
}

impl ScalarValue {
    fn edge(self, weight: Weight) -> Edge {
        self.1.map(|i| (i, weight))
    }
}

impl Graph {
    fn input(&mut self, x: Value) -> ScalarValue {
        let index = self.0.len();
        self.0.push(Node { parents: [None; 2], divisor: None, derivative: None });
        ScalarValue(x, Some(index))
    }

    fn node(&mut self, a: Edge, b: Edge, divisor: Option<Value>) -> Option<usize> {
        if a.is_none() && b.is_none() {
            return None;
        }
        let index = self.0.len();
        self.0.push(Node { parents: [a, b], divisor, derivative: None });
        Some(index)
    }

    fn record(&mut self, x: Value, a: Edge, b: Edge, divisor: Option<Value>) -> ScalarValue {
        ScalarValue(x, self.node(a, b, divisor))
    }

    // Fixed inputs occupy the graph prefix. Slice loads contribute seeds
    // later in the graph, only on paths where they were evaluated.
    fn forward<'tcx>(&mut self, fx: &mut FunctionCx<'_, '_, 'tcx>, seeds: &[Value], lane: usize) {
        for (i, node) in self.0.iter_mut().enumerate() {
            node.derivative = seeds.get(i).copied().map(Differential::seed);
        }
        for input in &self.1 {
            let layout = fx.layout_of(Ty::new_float(fx.tcx, input.format));
            let slot = CPlace::for_ptr(Pointer::new(input.shadows[lane]), layout);
            self.0[input.node].derivative = Some(Differential::seed(slot.to_cvalue(fx).load_scalar(fx)));
        }
        for i in seeds.len()..self.0.len() {
            let node = self.0[i];
            let mut sum = None;
            for (parent, weight) in node.parents.into_iter().flatten() {
                if let Some(d) = self.0[parent].derivative {
                    d.apply(fx, weight).accumulate(fx, &mut sum);
                }
            }
            if let Some(d) = sum {
                let mut value = d.divide(fx, node.divisor);
                value.value = node.forward_sum(fx, value.value, |j| self.0[j].derivative);
                self.0[i].derivative = Some(value);
            }
        }
    }

    // Transpose the same local linear maps. In particular the derivative
    // of a/b is (da - (a/b)*db)/b, so divide the incoming seed first.
    fn reverse(&mut self, fx: &mut FunctionCx<'_, '_, '_>, result: ScalarValue, seed: Value) {
        // An in-place update can seed a second output, including a
        // later node or the very same node as the returned expression.
        if let Some(index) = result.1 {
            Differential::seed(seed).accumulate(fx, &mut self.0[index].derivative);
        }
        for i in (0..self.0.len()).rev() {
            let node = self.0[i];
            let Some(d) = node.derivative else { continue };
            let divided = d.divide(fx, node.divisor);
            for (parent, weight) in node.parents.into_iter().flatten() {
                let term = match weight {
                    Weight::JointDivisor { numerator, divisor, quotient } =>
                        d.apply(fx, Weight::FixedNumerator { numerator, divisor, quotient }),
                    _ => divided.apply(fx, weight),
                };
                term.accumulate(fx, &mut self.0[parent].derivative);
            }
        }
    }
}

// A literal +/-1 numerator has no tangent. The signed reciprocal
// derivative can divide the seed twice even when the primal overflows.
fn reciprocal_weight<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, op: &Operand<'tcx>, ty: Ty<'tcx>, divisor: Value,
) -> Option<Weight> {
    let (positive, negative) = if ty == fx.tcx.types.f32 {
        (1f32.to_bits() as u128, (-1f32).to_bits() as u128)
    } else if ty == fx.tcx.types.f64 {
        (1f64.to_bits() as u128, (-1f64).to_bits() as u128)
    } else {
        return None;
    };
    let scalar = crate::constant::eval_mir_constant(fx, op.constant()?).0.try_to_scalar_int()?;
    let bits = scalar.to_uint(scalar.size());
    (bits == positive || bits == negative).then_some(Weight::SquaredQuotient {
        divisor, negate: bits == positive,
    })
}

fn statement_owner(
    body: &Body<'_>, mut scope: mir::SourceScope, active: Option<DefId>,
) -> Option<DefId> {
    loop {
        let data = &body.source_scopes[scope];
        if let Some((instance, _)) = data.inlined { return Some(instance.def_id()); }
        let Some(parent) = data.parent_scope else { return active };
        scope = parent;
    }
}

// The pinned standard library uses 0.5 * ln_1p(2*x/(1-x)). Near
// -1, rounding the inner ratio loses half of the derivative. Preserve
// its primal instructions, but connect the final multiplication to x
// with the equivalent derivative 1/((1-x)*(1+x)). Only recognize the
// actual std method, including its inlined MIR, and this graph shape.
fn atanh_scale<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, scope: mir::SourceScope,
    graph: &mut Graph, active: Option<DefId>, ty: Ty<'tcx>, op: &Operand<'tcx>, half: Value, log: ScalarValue,
) -> Option<ScalarValue> {
    use Weight::*;
    let tcx = fx.tcx;
    if !native_float(ty) { return None; }
    let literal = op.constant()?;
    let [Some((ratio, Unit)), None] = graph.0[log.1?].parents else { return None };
    let [Some((top, Unit)), Some((bottom, JointDivisor { numerator, divisor, .. }))]
        = graph.0[ratio].parents else { return None };
    let [None, Some((input, Product(_)))] = graph.0[top].parents else { return None };
    let [None, Some((other, Neg))] = graph.0[bottom].parents else { return None };
    if input != other { return None; }
    let method = statement_owner(body, scope, active)?;
    if method.is_local() || tcx.lang_items().start_fn()?.krate != method.krate
        || tcx.crate_name(method.krate).as_str() != "std" || tcx.opt_item_name(method)?.as_str() != "atanh"
    {
        return None;
    }
    let owner = tcx.inherent_impl_of_assoc(method)?;
    if tcx.type_of(owner).instantiate_identity().skip_norm_wip() != ty { return None; }
    let single = ty == tcx.types.f32;
    let scalar = crate::constant::eval_mir_constant(fx, literal).0.try_to_scalar_int()?;
    let expected = if single { 0.5f32.to_bits() as u128 } else { 0.5f64.to_bits() as u128 };
    if scalar.to_uint(scalar.size()) != expected { return None; }
    let one = fx.bcx.ins().fadd(half, half);
    let x = fx.bcx.ins().fmul(half, numerator);
    let plus = fx.bcx.ins().fadd(one, x);
    let denominator = fx.bcx.ins().fmul(divisor, plus);
    let zero = fx.bcx.ins().fsub(one, one);
    let outside = fx.bcx.ins().fcmp(FloatCC::LessThan, denominator, zero);
    let nan = if single { fx.bcx.ins().f32const(f32::NAN) } else { fx.bcx.ins().f64const(f64::NAN) };
    let denominator = fx.bcx.ins().select(outside, nan, denominator);
    let y = fx.bcx.ins().fmul(half, log.0);
    Some(graph.record(y, Some((input, Unit)), None, Some(denominator)))
}

// Only fold the two forms emitted by core::midpoint itself. Require
// the intermediate sum or half-products to be in the same MIR block
// and source scope, not part of an arbitrary argument expression.
fn midpoint_sum<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, scope: mir::SourceScope,
    preceding: &[mir::Statement<'tcx>], graph: &mut Graph, active: Option<DefId>, ty: Ty<'tcx>,
    op: BinOp, operands: &(Operand<'tcx>, Operand<'tcx>), a: ScalarValue, b: ScalarValue,
) -> Option<ScalarValue> {
    use Weight::*;
    let source = a.1?;
    if !native_float(ty) { return None; }
    if op == BinOp::Mul && b.1.is_some() { return None; }
    let method = statement_owner(body, scope, active)?;
    // Some targets implement f32::midpoint in f64 arithmetic.
    let widened = ty == fx.tcx.types.f64
        && core_float_method(fx.tcx, method, fx.tcx.types.f32)
            .is_some_and(|name| name.as_str() == "midpoint");
    if !widened && core_float_method(fx.tcx, method, ty)?.as_str() != "midpoint" {
        return None;
    }
    let previous = |operand: &Operand<'tcx>, expected| {
        let local = operand.place()?.as_local()?;
        preceding.iter().rev().find_map(|stmt| {
            let StatementKind::Assign(pair) = &stmt.kind else { return None };
            if pair.0.local != local { return None; }
            Some(stmt.source_info.scope == scope
                && matches!(&pair.1, Rvalue::BinaryOp(kind, _) if *kind == expected))
        })
    };
    let (left, right, half) = if op == BinOp::Mul {
        if previous(&operands.0, BinOp::Add) != Some(true) { return None; }
        let [Some((left, Unit)), Some((right, Unit))] = graph.0[source].parents else { return None };
        (left, right, b.0)
    } else {
        if previous(&operands.0, BinOp::Mul) != Some(true)
            || previous(&operands.1, BinOp::Mul) != Some(true) { return None; }
        let [Some((left, Product(half))), None] = graph.0[source].parents else { return None };
        let [Some((right, Product(_))), None] = graph.0[b.1?].parents else { return None };
        (left, right, half)
    };
    // When x.midpoint(x) promotes x twice, combine the two edges
    // before casting back. Halving each reverse seed separately would
    // round both halves of the smallest f32 subnormal to zero.
    let same_cast = widened && matches!((graph.0[left].parents, graph.0[right].parents),
        ([Some((x, FloatCast)), None], [Some((y, FloatCast)), None]) if x == y);
    let value = arithmetic(fx, op, a.0, b.0);
    if left == right || same_cast {
        return Some(graph.record(value, Some((left, Unit)), None, None));
    }
    Some(graph.record(value, Some((left, Midpoint(half))), Some((right, Midpoint(half))), None))
}

fn binary(
    fx: &mut FunctionCx<'_, '_, '_>, graph: &mut Graph, op: BinOp, a: ScalarValue, b: ScalarValue,
) -> Option<ScalarValue> {
    use Weight::*;
    Some(match op {
        BinOp::Add => graph.record(arithmetic(fx, BinOp::Add, a.0, b.0), a.edge(Unit), b.edge(Unit), None),
        BinOp::Sub => graph.record(arithmetic(fx, BinOp::Sub, a.0, b.0), a.edge(Unit), b.edge(Neg), None),
        BinOp::Mul => graph.record(arithmetic(fx, BinOp::Mul, a.0, b.0), a.edge(Product(b.0)), b.edge(Product(a.0)), None),
        BinOp::Rem => {
            let ty = fx.bcx.func.dfg.value_type(a.0);
            let name = if ty == types::F32 { "fmodf" } else { "fmod" };
            let abi = AbiParam::new(ty);
            let r = fx.lib_call(name, vec![abi, abi], vec![abi], &[a.0, b.0])[0];
            let divisor = b.1.map(|index| {
                // Recover the integer quotient from the actual remainder.
                // Truncating the rounded division alone can cross a boundary.
                let multiple = fx.bcx.ins().fsub(a.0, r);
                let ratio = fx.bcx.ins().fdiv(multiple, b.0);
                let quotient = fx.bcx.ins().nearest(ratio);
                (index, NegativeProduct(quotient))
            });
            graph.record(r, a.edge(Unit), divisor, None)
        }
        BinOp::Div => {
            let q = arithmetic(fx, BinOp::Div, a.0, b.0);
            let ty = fx.bcx.func.dfg.value_type(q);
            let native = matches!(ty, types::F32 | types::F64);
            if native && a.1.is_some() && a.1 == b.1 && a.0 == b.0 {
                // The same primal SSA value and derivative node on both
                // sides give a constant one wherever the quotient exists.
                // Mask before propagating a seed that might overflow on
                // either edge. At zero, infinity or NaN, propagate NaN.
                let undefined = fx.bcx.ins().fcmp(FloatCC::NotEqual, q, q);
                let zero = if ty == types::F32 { fx.bcx.ins().f32const(0.) }
                    else { fx.bcx.ins().f64const(0.) };
                let gated = graph.record(q, a.edge(Selected { enabled: undefined, zero }), None, None);
                graph.record(q, gated.edge(Product(q)), None, None)
            } else if native && a.1.is_none() {
                let weight = FixedNumerator { numerator: a.0, divisor: b.0, quotient: q };
                graph.record(q, None, b.edge(weight), None)
            } else {
                let weight = if native {
                    JointDivisor { numerator: a.0, divisor: b.0, quotient: q }
                } else { NegativeProduct(q) };
                graph.record(q, a.edge(Unit), b.edge(weight), Some(b.0))
            }
        }
        _ => return None,
    })
}

// A debug build can retain an index temporary and its bounds assert
// even when the source index was a literal. Resolve only unaliased,
// single-definition temporaries, never arbitrary control-flow values.
fn definition<'a, 'tcx>(body: &'a Body<'tcx>, local: mir::Local) -> Option<&'a Rvalue<'tcx>> {
    use mir::visit::{PlaceContext, VisitPlacesWith, Visitor};
    if local.index() <= body.arg_count {
        return None;
    }
    let mut writes = 0;
    let mut borrowed = false;
    VisitPlacesWith(|place: Place<'tcx>, context: PlaceContext| {
        if place.local == local {
            borrowed |= context.is_borrow() || context.is_address_of();
            writes += usize::from(context.is_mutating_use());
        }
    }).visit_body(body);
    if borrowed || writes != 1 {
        return None;
    }
    for block in body.basic_blocks.iter() {
        for stmt in &block.statements {
            if let StatementKind::Assign(a) = &stmt.kind
                && a.0.local == local && a.0.projection.is_empty()
            {
                return Some(&a.1);
            }
        }
    }
    None
}

// A const pointer may have been built with transmute. The allocation
// must name a real function at offset zero, with the exact signature.
fn constant_item<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, op: &Operand<'tcx>,
) -> Option<Ty<'tcx>> {
    use rustc_middle::ty::layout::HasTypingEnv as _;
    op.constant()?;
    let tcx = fx.tcx;
    let pointer = op.ty(body, tcx);
    if !matches!(pointer.kind(), ty::FnPtr(..)) { return None; }
    let item = primal(fx, op)?.ty(tcx, fx.typing_env());
    if !matches!(item.kind(), ty::FnDef(..)) { return None; }
    (pointer.fn_sig(tcx) == item.fn_sig(tcx)).then_some(item)
}

// Follow only local, unaliased copies of an actual item coercion.
// Reassignment, function parameters and pointer bitcasts are opaque.
fn static_item<'tcx>(
    fx: &FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, mut local: mir::Local,
) -> Option<Ty<'tcx>> {
    let tcx = fx.tcx;
    for _ in 0..16 {
        if !matches!(body.local_decls[local].ty.kind(), ty::FnPtr(..)) { return None; }
        match definition(body, local)? {
            Rvalue::Cast(CastKind::PointerCoercion(PointerCoercion::ReifyFnPointer(_), _), op, _)
                if op.constant().is_some() => {
                    let item = op.ty(body, tcx);
                    return matches!(item.kind(), ty::FnDef(..)).then_some(item);
                }
            Rvalue::Use(op, _) if op.constant().is_some() => return constant_item(fx, body, op),
            Rvalue::Use(op, _) => local = op.place()?.as_local()?,
            _ => return None,
        }
    }
    None
}

fn index_local<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, local: mir::Local,
) -> Option<u64> {
    let Rvalue::Use(value, _) = definition(body, local)? else { return None };
    if body.local_decls[local].ty != fx.tcx.types.usize {
        return None;
    }
    crate::constant::eval_mir_constant(fx, value.constant()?).0.try_to_target_usize(fx.tcx)
}

fn index_value<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, op: &Operand<'tcx>,
) -> Option<u64> {
    if op.ty(body, fx.tcx) != fx.tcx.types.usize {
        return None;
    }
    if let Some(p) = op.place() {
        if !p.projection.is_empty() { return None; }
        return index_local(fx, body, p.local);
    }
    crate::constant::eval_mir_constant(fx, op.constant()?).0.try_to_target_usize(fx.tcx)
}

fn bounds<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, rhs: &Rvalue<'tcx>,
) -> Option<bool> {
    let Rvalue::BinaryOp(BinOp::Lt, operands) = rhs else { return None };
    Some(index_value(fx, body, &operands.0)? < index_value(fx, body, &operands.1)?)
}

fn proven<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, cond: &Operand<'tcx>,
) -> Option<bool> {
    if let Some(p) = cond.place() {
        if !p.projection.is_empty() { return None; }
        return bounds(fx, body, definition(body, p.local)?);
    }
    crate::constant::eval_mir_constant(fx, cond.constant()?).0.try_to_bool()
}

fn record_type(ty: Ty<'_>) -> bool {
    match *ty.kind() {
        ty::Tuple(..) | ty::Array(..) => true,
        ty::Adt(def, _) => def.is_struct() && def.repr().pack.is_none() && !def.repr().simd(),
        _ => false,
    }
}

fn value_record(ty: Ty<'_>) -> bool {
    record_type(ty) && matches!(ty.kind(), ty::Tuple(..) | ty::Adt(..))
}

// The wrapper tuple keeps zero-sized arguments even when the native ABI
// omits them. An unused marker may be skipped only if it has no destructor.
fn unused_marker<'tcx>(tcx: TyCtxt<'tcx>, body: &Body<'tcx>, arg: mir::Local) -> bool {
    use mir::visit::{PlaceContext, VisitPlacesWith, Visitor};
    let ty = body.local_decls[arg].ty;
    if !value_record(ty) || !crate::FullyMonomorphizedLayoutCx(tcx).layout_of(ty).is_zst()
        || ty.needs_drop(tcx, ty::TypingEnv::fully_monomorphized())
    {
        return false;
    }
    let mut used = false;
    VisitPlacesWith(|place: Place<'tcx>, context: PlaceContext| {
        used |= place.local == arg && context.is_use();
    }).visit_body(body);
    !used
}

fn shared_scalar<'tcx>(arg: Ty<'tcx>, ty: Ty<'tcx>) -> bool {
    matches!(*arg.kind(), ty::Ref(_, target, m) if !m.is_mut() && target == ty)
}

fn scalar_box<'tcx>(target: Ty<'tcx>, ty: Ty<'tcx>) -> bool {
    matches!(*target.kind(), ty::Adt(def, args) if def.is_box() && args.type_at(0) == ty)
}

// Before optimization rustc may copy the Box first, then read its first
// field. Other versions read the first field directly from the reference.
// Accept only those compiler projections, never a user-defined Deref impl.
fn box_load<'tcx>(body: &Body<'tcx>, op: &Operand<'tcx>, ty: Ty<'tcx>) -> Option<mir::Local> {
    let p = op.place()?;
    let ty::Ref(_, target, _) = *body.local_decls[p.local].ty.kind() else { return None };
    if p.local.index() > body.arg_count || !scalar_box(target, ty) {
        return None;
    }
    match &p.projection[..] {
        [PlaceElem::Deref] => Some(p.local),
        [PlaceElem::Deref, PlaceElem::Field(i, _)] if i.index() == 0 => Some(p.local),
        _ => None,
    }
}

fn box_pointer<'tcx>(body: &Body<'tcx>, local: mir::Local, ty: Ty<'tcx>) -> Option<mir::Local> {
    let Rvalue::Cast(CastKind::BoxDerefTransmute, op, _) = definition(body, local)? else {
        return None;
    };
    let p = op.place()?;
    let Rvalue::Use(load, _) = definition(body, p.local)? else { return None };
    let projected = load.place()?.projection.len() == 2;
    if !(projected && p.projection.is_empty()
        || !projected && matches!(&p.projection[..], [PlaceElem::Field(i, _)] if i.index() == 0))
    {
        return None;
    }
    box_load(body, load, ty)
}

fn slice_header<'tcx>(tcx: TyCtxt<'tcx>, target: Ty<'tcx>, ty: Ty<'tcx>) -> bool {
    let ty::Adt(def, _) = *target.kind() else { return false };
    if !def.is_struct() || def.repr().pack.is_some() || def.repr().simd()
        || def.non_enum_variant().fields.len() != 2
    {
        return false;
    }
    let cx = crate::FullyMonomorphizedLayoutCx(tcx);
    let layout = cx.layout_of(target);
    !layout.is_sized() && layout.field(&cx, 0).ty == ty
        && matches!(*layout.field(&cx, 1).ty.kind(), ty::Slice(t) if t == ty)
}

// The upstream type-analysis union overlays a float and its integer bits.
// Only admit an initialized scalar-sized payload. Every variant must cover
// the full storage, without padding, pointers, or weaker alignment. All
// matching float fields alias, so choose one field as their common key.
fn union_scalar<'tcx>(tcx: TyCtxt<'tcx>, arg: Ty<'tcx>, ty: Ty<'tcx>) -> Option<FieldIdx> {
    let ty::Ref(_, target, m) = *arg.kind() else { return None };
    let ty::Adt(def, _) = *target.kind() else { return None };
    if !def.is_union() || m.is_mut() || def.repr().pack.is_some()
        || !matches!(*ty.kind(), ty::Float(FloatTy::F32 | FloatTy::F64))
    {
        return None;
    }
    let cx = crate::FullyMonomorphizedLayoutCx(tcx);
    let layout = cx.layout_of(target);
    let scalar = cx.layout_of(ty);
    let count = def.non_enum_variant().fields.len();
    if !(1..=32).contains(&count) || layout.fields.count() != count
        || layout.size != scalar.size || layout.align.bytes() < scalar.align.bytes()
    {
        return None;
    }
    let mut field = None;
    for i in 0..count {
        let variant = layout.field(&cx, i);
        if variant.size != scalar.size || layout.fields.offset(i).bytes() != 0 { return None; }
        if variant.ty == ty {
            field.get_or_insert(FieldIdx::from_usize(i));
        } else if !variant.ty.is_integral() {
            return None;
        }
    }
    field
}

fn reference_input<'tcx>(tcx: TyCtxt<'tcx>, arg: Ty<'tcx>, ty: Ty<'tcx>) -> bool {
    if let ty::RawPtr(target, _) = *arg.kind() {
        return target == ty;
    }
    let ty::Ref(_, target, _) = *arg.kind() else { return false };
    if scalar_box(target, ty) || slice_header(tcx, target, ty)
        || union_scalar(tcx, arg, ty).is_some()
    {
        return true;
    }
    match *target.kind() {
        ty::Slice(elem) => elem == ty || elem.is_unit()
            || (native_float(ty) && record_type(elem)
                && matches!(*arg.kind(), ty::Ref(_, _, m) if !m.is_mut())),
        ty::Tuple(fields) => (1..=32).contains(&fields.len())
            && (0..fields.len()).all(|i| native_float(fields[i]) || fields[i] == ty || record_type(fields[i])
                || fields[i] == tcx.types.bool || counters::integer(fields[i])),
        ty::Array(elem, n) if elem == ty => matches!(n.try_to_target_usize(tcx), Some(1..=128)),
        ty::Array(elem, n) => record_type(elem)
            && matches!(n.try_to_target_usize(tcx), Some(1..=32)),
        // place_field follows rustc's field offsets for both the primal and
        // shadow. Packed fields may not satisfy the scalar's load alignment.
        ty::Adt(def, _) if record_type(target) => {
            let cx = crate::FullyMonomorphizedLayoutCx(tcx);
            let layout = cx.layout_of(target);
            let count = def.non_enum_variant().fields.len();
            if !layout.is_sized() || !(1..=32).contains(&count) || layout.fields.count() != count {
                return false;
            }
            (0..count).any(|i| {
                let field = layout.field(&cx, i).ty;
                field == ty || native_float(field) || record_type(field)
            })
        }
        _ => target == ty,
    }
}

#[derive(Clone, Copy, PartialEq)]
enum RecordStep {
    SharedScalar,
    Field(FieldIdx),
    Index(u64),
    DynamicIndex { len: u64, stride: u64 },
}

fn dynamic_path(key: &[RecordStep]) -> bool {
    key.iter().any(|s| matches!(s, RecordStep::DynamicIndex { .. }))
}

#[derive(Clone, Default)]
struct RefFields {
    raw_shadow: Option<Value>,
    // The primal fat pointer followed by its lane or gradient slices.
    slices: Vec<(Value, Value)>,
    arrays: Vec<(Vec<RecordStep>, Vec<Value>)>,
    values: Vec<ScalarValue>,
    // Each distinct field path has one derivative node, even when the
    // primal reads the same location repeatedly through different locals.
    keys: Option<Vec<Vec<RecordStep>>>,
}

fn record_field<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, p: Place<'tcx>, ty: Ty<'tcx>,
) -> Option<Vec<RecordStep>> {
    let arg = body.local_decls[p.local].ty;
    let (mut current, path) = match (*arg.kind(), p.projection.as_ref()) {
        (ty::Ref(_, target, _), [PlaceElem::Deref, path @ ..]) => (target, path),
        (_, path) if value_record(arg) => (arg, path),
        _ => return None,
    };
    if let [PlaceElem::Field(_, field_ty)] = path
        && *field_ty == ty && let Some(field) = union_scalar(fx.tcx, arg, ty)
    {
        return Some(vec![RecordStep::Field(field)]);
    }
    if !(1..=8).contains(&path.len()) { return None; }
    let mut key = Vec::with_capacity(path.len());
    for step in path {
        // Only descend through fields with the alignment expected by
        // place_field. In particular never traverse pointers or unions.
        if !record_type(current) { return None; }
        if let PlaceElem::Field(field, field_ty) = *step {
            key.push(RecordStep::Field(field));
            current = field_ty;
            continue;
        }
        let ty::Array(elem, n) = *current.kind() else { return None };
        let len = n.try_to_target_usize(fx.tcx)?;
        let i = match *step {
            PlaceElem::Index(local) => {
                if let Some(index) = index_local(fx, body, local) {
                    index
                } else if len != 0
                    && (native_float(ty) || ty == fx.tcx.types.bool || counters::integer(ty))
                    && matches!(*arg.kind(), ty::Ref(_, _, m) if !m.is_mut())
                    && body.local_decls[local].ty == fx.tcx.types.usize
                {
                    let stride = fx.layout_of(elem).size.bytes();
                    key.push(RecordStep::DynamicIndex { len, stride });
                    current = elem;
                    continue;
                } else { return None; }
            }
            PlaceElem::ConstantIndex { offset, from_end: false, .. } => offset,
            PlaceElem::ConstantIndex { offset, from_end: true, .. } => len.checked_sub(offset)?,
            _ => return None,
        };
        if i >= len { return None; }
        key.push(RecordStep::Index(i));
        current = elem;
    }
    // A by-value forward tangent has the same shared-reference fields.
    // Only follow the final, immutable reference to the selected scalar.
    if value_record(arg) && shared_scalar(current, ty) {
        key.push(RecordStep::SharedScalar);
        return Some(key);
    }
    (current == ty).then_some(key)
}

fn require_slice_bounds(
    fx: &mut FunctionCx<'_, '_, '_>, ok: Value, index: Value, len: Value,
) {
    let success = fx.bcx.create_block();
    let failure = fx.bcx.create_block();
    fx.bcx.ins().brif(ok, success, &[], failure, &[]);
    fx.bcx.switch_to_block(failure);
    let span = fx.mir.span;
    let args = [index, len, fx.get_caller_location(SourceInfo::outermost(span)).load_scalar(fx)];
    crate::base::codegen_panic_inner(fx, crate::base::RUSTLE_BOUNDS_PANIC,
        &args, mir::UnwindAction::Continue, span);
    fx.bcx.switch_to_block(success);
}

fn slice_address(
    fx: &mut FunctionCx<'_, '_, '_>, (ptr, len): (Value, Value), index: Value, size: i64,
) -> Value {
    // Each shadow is a separate safe Rust slice and can be shorter than
    // the primal. Never assume equal lengths or preload unselected paths.
    let ok = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, index, len);
    require_slice_bounds(fx, ok, index, len);
    let stride = fx.bcx.ins().iconst(fx.pointer_type, size);
    let offset = fx.bcx.ins().imul(index, stride);
    fx.bcx.ins().iadd(ptr, offset)
}

// Only the standard library Vec may use this path. A user-defined
// collection can attach arbitrary semantics to Deref, iter or sum.
fn vector_element<'tcx>(tcx: TyCtxt<'tcx>, target: Ty<'tcx>) -> Option<Ty<'tcx>> {
    let ty::Adt(def, args) = *target.kind() else { return None };
    if def.did().is_local() || tcx.crate_name(def.did().krate).as_str() != "alloc"
        || !tcx.is_diagnostic_item(rustc_span::sym::Vec, def.did())
    {
        return None;
    }
    Some(args.type_at(0))
}

// Recognize the trait declaration at O0 and the concrete Vec impl in
// inlined scopes. A same-named extension trait can return any subslice.
fn vector_view(tcx: TyCtxt<'_>, method: DefId) -> bool {
    let Some(vector) = tcx.get_diagnostic_item(rustc_span::sym::Vec) else { return false };
    let item = tcx.trait_item_of(method).unwrap_or(method);
    if let Some(parent) = tcx.trait_of_assoc(item) {
        if Some(parent) != tcx.lang_items().deref_trait() { return false; }
        if item == method { return true; }
    } else if tcx.inherent_impl_of_assoc(method).is_none()
        || tcx.opt_item_name(method).is_none_or(|name| name.as_str() != "as_slice")
    {
        return false;
    }
    let Some(owner) = tcx.impl_of_assoc(method) else { return false };
    method.krate == vector.krate
        && matches!(*tcx.type_of(owner).instantiate_identity().skip_norm_wip().kind(),
            ty::Adt(def, _) if def.did() == vector)
}

// Follow the pinned alloc field names, projecting through the real rustc
// layouts independently for every Vec. Capacity is never a slice length.
fn vector_slice<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, target: Ty<'tcx>, addr: Value,
) -> Option<(Value, Value)> {
    let value = CPlace::for_ptr(Pointer::new(addr), fx.layout_of(target));
    let field = |fx: &mut FunctionCx<'_, '_, 'tcx>, v: CPlace<'tcx>, name: &str| {
        let ty::Adt(def, _) = *v.layout().ty.kind() else { return None };
        if !def.is_struct() { return None; }
        let fields = &def.non_enum_variant().fields;
        let i = fields.iter().position(|f| f.name.as_str() == name)?;
        Some(v.place_field(fx, FieldIdx::from_usize(i)))
    };
    let len = field(fx, value, "len")?;
    let mut ptr = value;
    for name in ["buf", "inner", "ptr"] {
        ptr = field(fx, ptr, name)?;
    }
    if len.layout().ty != fx.tcx.types.usize
        || !matches!(*ptr.layout().ty.kind(), ty::Adt(def, args)
            if fx.tcx.lang_items().non_null_trait() == Some(def.did())
                && args.type_at(0) == fx.tcx.types.u8)
    {
        return None;
    }
    Some((ptr.to_cvalue(fx).load_scalar(fx), len.to_cvalue(fx).load_scalar(fx)))
}

// Accept only a complete std slice iterator sum. An arbitrary fold, adapter,
// subslice, side effect or change to the returned value must go through the
// general MIR path instead. In optimized MIR the two core methods can both
// be inlined, leaving an iterator constructor and a call to Iterator::fold.
fn is_slice_sum<'tcx>(tcx: TyCtxt<'tcx>, body: &Body<'tcx>, with_header: bool) -> bool {
    if body.arg_count != 1 {
        return false;
    }
    let input = body.args_iter().next().unwrap();
    let core_method = |id: DefId, name: &str| {
        tcx.lang_items().iterator_trait().is_some_and(|iterator| iterator.krate == id.krate)
            && tcx.opt_item_name(id).is_some_and(|symbol| symbol.as_str() == name)
    };
    let iterator = |id: DefId, name: &str| {
        core_method(id, name) && tcx.trait_of_assoc(id).is_some()
            && tcx.trait_of_assoc(id) == tcx.lang_items().iterator_trait()
    };
    let outer = |mut scope: mir::SourceScope| {
        let mut root = None;
        loop {
            let data = &body.source_scopes[scope];
            if let Some((instance, _)) = data.inlined {
                root = Some((scope, instance.def_id()));
            }
            let Some(parent) = data.parent_scope else { return root };
            scope = parent;
        }
    };
    let inert = |s: &mir::Statement<'tcx>| matches!(s.kind,
        StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop);
    let mut first = &body.basic_blocks[mir::START_BLOCK];
    let mut slice_input = Place::from(input);
    let vector = matches!(*body.local_decls[input].ty.kind(), ty::Ref(_, target, _)
        if vector_element(tcx, target).is_some());
    // The only elements reaching this shortcut are primitive floats.
    // core's copied/cloned adapters preserve both values and order.
    let adapter = |id: DefId| !with_header && !vector
        && (iterator(id, "copied") || iterator(id, "cloned"));
    let mut inlined_vector = false;
    if vector {
        // At low optimization Deref or Vec::as_slice precedes slice::iter.
        // At higher levels the entire chain is usually inlined.
        if first.statements.iter().all(inert) {
            let TerminatorKind::Call { func, args, destination, target: Some(next), .. } =
                &first.terminator().kind else { return false };
            let Some((method, _)) = func.const_fn_def() else { return false };
            if !vector_view(tcx, method)
                || args.len() != 1 || args[0].node.place() != Some(slice_input)
                || !destination.projection.is_empty()
            {
                return false;
            }
            slice_input = *destination;
            first = &body.basic_blocks[*next];
        } else {
            inlined_vector = true;
        }
    }
    let TerminatorKind::Call { func, args, destination, target: Some(next), .. } = &first.terminator().kind
        else { return false };
    let Some((callee, _)) = func.const_fn_def() else { return false };
    let mut statements = first.statements.iter().filter(|s| !inert(s)).peekable();
    if inlined_vector {
        // Consume only operations introduced by the standard view. Any
        // intervening user code invalidates the whole-slice shortcut.
        let mut scope = None;
        let mut pointer_read = false;
        let mut length_read = false;
        let mut raw = None;
        while let Some(stmt) = statements.peek() {
            let Some((id, method)) = outer(stmt.source_info.scope) else { return false };
            if core_method(method, "iter") { break; }
            if !vector_view(tcx, method) || scope.replace(id).is_some_and(|previous| previous != id)
            {
                return false;
            }
            let StatementKind::Assign(a) = &stmt.kind else { return false };
            if !a.0.projection.is_empty() { return false; }
            match &a.1 {
                Rvalue::Use(op, _) => {
                    let Some(p) = op.place() else { return false };
                    if p.local != input { return false; }
                    match &p.projection[..] {
                        [PlaceElem::Deref, PlaceElem::Field(i, _)] if i.index() == 1 && !length_read =>
                            length_read = true,
                        [PlaceElem::Deref, PlaceElem::Field(i, _), PlaceElem::Field(j, _),
                         PlaceElem::Field(k, _)] if i.index() == 0 && j.index() == 0
                            && k.index() == 0 && !pointer_read => pointer_read = true,
                        _ => return false,
                    }
                }
                Rvalue::Cast(..) => {}
                Rvalue::Aggregate(kind, _) if matches!(**kind, mir::AggregateKind::RawPtr(..)) => {
                    if raw.replace(a.0).is_some() { return false; }
                }
                _ => return false,
            }
            statements.next();
        }
        let Some(p) = raw else { return false };
        if !pointer_read || !length_read { return false; }
        slice_input = p;
    }
    // For a dynamically sized record, require the exact data flow
    // head + tail.iter().sum(). Match field indices, never field names.
    let is_field = |p: Place<'tcx>, i| p.local == input &&
        matches!(&p.projection[..], [PlaceElem::Deref, PlaceElem::Field(field, _)] if field.index() == i);
    let (head, slice) = if with_header {
        let Some(StatementKind::Assign(a)) = statements.next().map(|s| &s.kind) else { return false };
        let Rvalue::Use(x, _) = &a.1 else { return false };
        if !x.place().is_some_and(|p| is_field(p, 0)) || !a.0.projection.is_empty() { return false; }
        let Some(StatementKind::Assign(b)) = statements.next().map(|s| &s.kind) else { return false };
        let Rvalue::Ref(_, _, tail) = &b.1 else { return false };
        if !is_field(*tail, 1) || !b.0.projection.is_empty() { return false; }
        (Some(a.0), b.0)
    } else {
        (None, slice_input)
    };
    let (mut iter, mut reduce) = if core_method(callee, "iter") {
        if statements.next().is_some() || args.len() != 1
            || args[0].node.place() != Some(slice) || !destination.projection.is_empty()
        {
            return false;
        }
        let reduce = &body.basic_blocks[*next];
        if !reduce.statements.iter().all(inert) { return false; }
        (*destination, reduce)
    } else {
        let mut scope = None;
        // The inlined Vec dereference already supplied the length.
        let mut length = inlined_vector;
        let mut pointer = false;
        let mut value = None;
        let mut adapted = false;
        for stmt in statements {
            let Some((id, method)) = outer(stmt.source_info.scope) else { return false };
            if !adapted && adapter(method) {
                // Inlined Cloned can retain its one-field wrapper,
                // while Copied often disappears into Iterator::fold.
                let StatementKind::Assign(assign) = &stmt.kind else { return false };
                let Rvalue::Aggregate(_, items) = &assign.1 else { return false };
                if items.len() != 1 || value.is_none()
                    || items[FieldIdx::from_usize(0)].place() != value
                    || !assign.0.projection.is_empty()
                {
                    return false;
                }
                value = Some(assign.0);
                adapted = true;
                continue;
            }
            if adapted || !core_method(method, "iter") || scope.replace(id).is_some_and(|old| old != id) {
                return false;
            }
            let StatementKind::Assign(assign) = &stmt.kind else { return false };
            match &assign.1 {
                Rvalue::UnaryOp(mir::UnOp::PtrMetadata, op) => {
                    if op.place() != Some(slice) { return false; }
                    length = true;
                }
                Rvalue::RawPtr(_, p) => {
                    if !(p.local == slice.local && matches!(&p.projection[..], [PlaceElem::Deref])
                        || with_header && is_field(*p, 1)) { return false; }
                    pointer = true;
                }
                Rvalue::Aggregate(..) => {
                    if value.replace(assign.0).is_some() { return false; }
                }
                Rvalue::Cast(..) | Rvalue::BinaryOp(BinOp::Offset, _) => {}
                _ => return false,
            }
        }
        let Some(iter) = value else { return false };
        if !pointer || !length { return false; }
        (iter, first)
    };
    if let TerminatorKind::Call { func, args, destination, target: Some(next), .. }
        = &reduce.terminator().kind
        && let Some((method, _)) = func.const_fn_def() && adapter(method)
    {
        if args.len() != 1 || args[0].node.place() != Some(iter)
            || !destination.projection.is_empty()
        {
            return false;
        }
        iter = *destination;
        reduce = &body.basic_blocks[*next];
        if !reduce.statements.iter().all(inert) { return false; }
    }
    let term = reduce.terminator();
    let TerminatorKind::Call { func, args, destination, target: Some(next), .. } = &term.kind
        else { return false };
    let Some((method, _)) = func.const_fn_def() else { return false };
    if !destination.projection.is_empty()
        || args.first().and_then(|a| a.node.place()) != Some(iter)
    {
        return false;
    }
    let ret = &body.basic_blocks[*next];
    let mut final_ops = ret.statements.iter().filter(|s| !inert(s));
    if let Some(head) = head {
        let Some(StatementKind::Assign(add)) = final_ops.next().map(|s| &s.kind) else { return false };
        let Rvalue::BinaryOp(BinOp::Add, pair) = &add.1 else { return false };
        if add.0 != Place::from(mir::RETURN_PLACE) || pair.0.place() != Some(head)
            || pair.1.place() != Some(*destination) { return false; }
    } else if *destination != Place::from(mir::RETURN_PLACE) {
        return false;
    }
    final_ops.next().is_none() && matches!(ret.terminator().kind, TerminatorKind::Return)
        && ((args.len() == 1 && iterator(method, "sum"))
            || (args.len() == 3 && iterator(method, "fold")
                && outer(term.source_info.scope).is_some_and(|(_, id)| iterator(id, "sum"))))
}

fn slice_sum<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, ty: Ty<'tcx>, slices: &[(Value, Value)],
    heads: &[CPlace<'tcx>], output: &Output<'tcx>,
) {
    let layout = fx.layout_of(ty);
    // Check the entire shadow range before writing any gradient. Report
    // the first missing element, including for an empty shadow.
    for &(_, len) in &slices[1..] {
        let ok = fx.bcx.ins().icmp(IntCC::UnsignedLessThanOrEqual, slices[0].1, len);
        require_slice_bounds(fx, ok, len, len);
    }
    let stride = fx.bcx.ins().iconst(fx.pointer_type, layout.size.bytes() as i64);
    let float = fx.clif_type(ty).unwrap();
    let header = fx.bcx.create_block();
    let body = fx.bcx.create_block();
    let done = fx.bcx.create_block();
    let index = fx.bcx.append_block_param(header, fx.pointer_type);
    let zero = fx.bcx.ins().iconst(fx.pointer_type, 0);
    let negative_zero = if ty == fx.tcx.types.f32 {
        fx.bcx.ins().f32const(-0.0)
    } else {
        fx.bcx.ins().f64const(-0.0)
    };
    let tangent_zero = fx.bcx.ins().fneg(negative_zero);
    let mut start = vec![zero.into()];
    let mut sums = Vec::new();
    for i in 0..=output.directions.len() {
        sums.push(fx.bcx.append_block_param(header, float));
        start.push(if i == 0 { negative_zero } else { tangent_zero }.into());
    }
    fx.bcx.ins().jump(header, &start);
    fx.bcx.switch_to_block(header);
    let more = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, index, slices[0].1);
    fx.bcx.ins().brif(more, body, &[], done, &[]);
    fx.bcx.switch_to_block(body);
    let one = fx.bcx.ins().iconst(fx.pointer_type, 1);
    let next = fx.bcx.ins().iadd(index, one);
    let mut updated = vec![next.into()];
    let offset = fx.bcx.ins().imul(index, stride);
    for (i, &(ptr, _)) in slices.iter().enumerate() {
        let address = fx.bcx.ins().iadd(ptr, offset);
        let place = CPlace::for_ptr(Pointer::new(address), layout);
        let value = place.to_cvalue(fx).load_scalar(fx);
        if i != 0 && let Some(seed) = output.seed {
            let sum = fx.bcx.ins().fadd(value, seed);
            place.write_cvalue(fx, CValue::by_val(sum, layout));
        } else {
            updated.push(fx.bcx.ins().fadd(sums[i], value).into());
        }
    }
    // A Const slice has no shadow pointers. Its primal is still reduced,
    // while each forward lane keeps its initial zero through the loop.
    if slices.len() == 1 {
        for &tangent in &sums[1..] {
            updated.push(tangent.into());
        }
    }
    fx.bcx.ins().jump(header, &updated);
    fx.bcx.switch_to_block(done);
    for (i, &head) in heads.iter().enumerate() {
        let value = head.to_cvalue(fx).load_scalar(fx);
        if i != 0 && let Some(seed) = output.seed {
            let sum = fx.bcx.ins().fadd(value, seed);
            head.write_cvalue(fx, CValue::by_val(sum, layout));
        } else {
            sums[i] = fx.bcx.ins().fadd(value, sums[i]);
        }
    }
    if !output.keep_primal { sums.remove(0); }
    write_result(fx, output, sums);
}

// Recognize a transparent copy wrapper from its actual operations. In
// particular a user helper with the same signature may modify the buffer.
fn copies_elements<'tcx>(tcx: TyCtxt<'tcx>, id: DefId, ty: Ty<'tcx>) -> bool {
    if tcx.is_diagnostic_item(rustc_span::sym::ptr_copy_nonoverlapping, id) {
        return true;
    }
    if !matches!(tcx.def_kind(id), rustc_hir::def::DefKind::Fn)
        || tcx.generics_of(id).count() != 0 || !tcx.is_mir_available(id)
    {
        return false;
    }
    let body = tcx.optimized_mir(id);
    let args: Vec<_> = body.args_iter().collect();
    let [src, dst, count] = args.as_slice() else { return false };
    if !matches!(*body.local_decls[*src].ty.kind(), ty::RawPtr(t, m) if t == ty && !m.is_mut())
        || !matches!(*body.local_decls[*dst].ty.kind(), ty::RawPtr(t, m) if t == ty && m.is_mut())
        || body.local_decls[*count].ty != tcx.types.usize
        || !body.local_decls[mir::RETURN_PLACE].ty.is_unit()
    {
        return false;
    }
    let same = |ops: [&Operand<'tcx>; 3]| ops.into_iter().zip(&args)
        .all(|(op, local)| op.place() == Some(Place::from(*local)));
    let mut block = mir::START_BLOCK;
    let mut copied = false;
    loop {
        for s in &body.basic_blocks[block].statements {
            match &s.kind {
                StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop => {}
                StatementKind::Assign(a) if a.0 == Place::from(mir::RETURN_PLACE)
                    && matches!(&a.1, Rvalue::Use(Operand::Constant(_), _)) => {}
                StatementKind::Intrinsic(op) if !copied => {
                    let mir::NonDivergingIntrinsic::CopyNonOverlapping(c) = &**op else { return false };
                    if !same([&c.src, &c.dst, &c.count]) { return false; }
                    copied = true;
                }
                _ => return false,
            }
        }
        match &body.basic_blocks[block].terminator().kind {
            TerminatorKind::Return => return copied,
            TerminatorKind::Call { func, args, target: Some(next), .. } if !copied => {
                let Some((copy, _)) = func.const_fn_def() else { return false };
                if !tcx.is_diagnostic_item(rustc_span::sym::ptr_copy_nonoverlapping, copy)
                    || args.len() != 3 || !same([&args[0].node, &args[1].node, &args[2].node])
                {
                    return false;
                }
                block = *next;
                copied = true;
            }
            _ => return false,
        }
    }
}

// Follow only address-preserving casts from a borrowed array to a fresh,
// equal-sized local. Require a full-length copy before the first read.
fn array_copy<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, ty: Ty<'tcx>,
) -> Option<(mir::Local, BasicBlock)> {
    let tcx = fx.tcx;
    let input = body.args_iter().next()?;
    let ty::Ref(_, array, _) = *body.local_decls[input].ty.kind() else { return None };
    let ty::Array(elem, n) = *array.kind() else { return None };
    if elem != ty || body.arg_count != 1 { return None; }
    let len = n.try_to_target_usize(tcx)?;
    #[derive(Clone, Copy, PartialEq)]
    enum Origin { Input, Local }
    let mut origins = vec![None; body.local_decls.len()];
    origins[input.index()] = Some(Origin::Input);
    let mut buffer = None;
    let mut block = mir::START_BLOCK;
    for _ in 0..3 {
        for s in &body.basic_blocks[block].statements {
            let assign = match &s.kind {
                StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop => continue,
                StatementKind::Assign(a) => a,
                _ => return None,
            };
            let (dst, rhs) = &**assign;
            if !dst.projection.is_empty() || dst.local.index() <= body.arg_count
                || Some(dst.local) == buffer || origins[dst.local.index()].is_some()
            {
                return None;
            }
            let origin = match rhs {
                Rvalue::Repeat(Operand::Constant(_), _) if body.local_decls[dst.local].ty == array => {
                    if buffer.replace(dst.local).is_some() { return None; }
                    continue;
                }
                Rvalue::Ref(_, _, p) if p.projection.is_empty() && Some(p.local) == buffer => Origin::Local,
                Rvalue::Cast(CastKind::PointerCoercion(PointerCoercion::Unsize, _) | CastKind::PtrToPtr, op, _) =>
                    origins[op.place()?.as_local()?.index()]?,
                Rvalue::RawPtr(_, p) if matches!(&p.projection[..], [PlaceElem::Deref]) =>
                    origins[p.local.index()]?,
                _ => return None,
            };
            origins[dst.local.index()] = Some(origin);
        }
        let TerminatorKind::Call { func, args, destination, target: Some(next), .. } =
            &body.basic_blocks[block].terminator().kind else { return None };
        let (id, _) = func.const_fn_def()?;
        let source = |i: usize| origins[args.get(i)?.node.place()?.as_local()?.index()];
        if args.len() == 3 {
            if source(0)? != Origin::Input || source(1)? != Origin::Local
                || !matches!(*args[0].node.ty(body, tcx).kind(), ty::RawPtr(t, m) if t == ty && !m.is_mut())
                || !matches!(*args[1].node.ty(body, tcx).kind(), ty::RawPtr(t, m) if t == ty && m.is_mut())
                || !body.local_decls[destination.as_local()?].ty.is_unit()
                || index_value(fx, body, &args[2].node)? != len
                || !copies_elements(tcx, id, ty)
            {
                return None;
            }
            return Some((buffer?, *next));
        }
        let origin = source(0)?;
        let method = if origin == Origin::Input { "as_ptr" } else { "as_mut_ptr" };
        if args.len() != 1 || id.is_local() || tcx.crate_name(id.krate).as_str() != "core"
            || tcx.opt_item_name(id)?.as_str() != method
            || !matches!(*args[0].node.ty(body, tcx).kind(), ty::Ref(_, t, _) if matches!(*t.kind(), ty::Slice(e) if e == ty))
        {
            return None;
        }
        let local = destination.as_local()?;
        if local.index() <= body.arg_count || origins[local.index()].replace(origin).is_some() { return None; }
        block = *next;
    }
    None
}

// The shadow dereference is introduced here, so the primal MIR has no
// assertion for it. Reject null or misaligned shadows before accessing them.
fn check_shadow(fx: &mut FunctionCx<'_, '_, '_>, ptr: Value, align: i64) {
    let span = fx.mir.span;
    let present = fx.bcx.create_block();
    let missing = fx.bcx.create_block();
    let aligned = fx.bcx.create_block();
    let bad = fx.bcx.create_block();
    fx.bcx.ins().brif(ptr, present, &[], missing, &[]);
    fx.bcx.switch_to_block(missing);
    let location = fx.get_caller_location(SourceInfo::outermost(span)).load_scalar(fx);
    crate::base::codegen_panic_inner(fx, crate::base::RUSTLE_NULL_PANIC,
        &[location], mir::UnwindAction::Unreachable, span);
    fx.bcx.switch_to_block(present);
    let mask = fx.bcx.ins().iconst(fx.pointer_type, align - 1);
    let low = fx.bcx.ins().band(ptr, mask);
    fx.bcx.ins().brif(low, bad, &[], aligned, &[]);
    fx.bcx.switch_to_block(bad);
    let required = fx.bcx.ins().iconst(fx.pointer_type, align);
    let location = fx.get_caller_location(SourceInfo::outermost(span)).load_scalar(fx);
    crate::base::codegen_panic_inner(fx, crate::base::RUSTLE_ALIGNMENT_PANIC,
        &[required, ptr, location], mir::UnwindAction::Unreachable, span);
    fx.bcx.switch_to_block(aligned);
}

fn trig_pair_type<'tcx>(ty: Ty<'tcx>, scalar: Ty<'tcx>) -> bool {
    matches!(*scalar.kind(), ty::Float(FloatTy::F32 | FloatTy::F64))
        && matches!(*ty.kind(), ty::Tuple(t) if t.len() == 2 && t[0] == scalar && t[1] == scalar)
}

// A dynamic field follows the same path-sensitive load and shadow
// addressing rules as a slice. Never touch an unselected element.
fn indexed_input<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, graph: &mut Graph, ty: Ty<'tcx>,
    primal: (Value, Value), slots: &[(Value, Value)], index: Value,
) -> Option<ScalarValue> {
    let layout = fx.layout_of(ty);
    let size = layout.size.bytes() as i64;
    let addr = slice_address(fx, primal, index, size);
    let shadows = slots.iter().map(|&slot| slice_address(fx, slot, index, size)).collect();
    indirect_scalar(fx, graph, ty, addr, shadows)
}

fn indirect_scalar<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, graph: &mut Graph, ty: Ty<'tcx>,
    addr: Value, shadows: Vec<Value>,
) -> Option<ScalarValue> {
    let layout = fx.layout_of(ty);
    let place = CPlace::for_ptr(Pointer::new(addr), layout);
    let scalar = place.to_cvalue(fx).load_scalar(fx);
    if shadows.is_empty() {
        // The checked primal load participates as a coefficient,
        // never as a node with a missing tangent or adjoint.
        return Some(ScalarValue(scalar, None));
    }
    let input = graph.input(scalar);
    let ty::Float(format) = *ty.kind() else { return None };
    graph.1.push(IndirectInput { node: input.1.unwrap(), format, shadows });
    Some(input)
}

fn array_field_addresses<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, record: &RefFields, key: &[RecordStep],
    p: Place<'tcx>, locals: &[Option<ScalarValue>],
) -> Option<(Value, Vec<Value>)> {
    let (_, lanes) = record.arrays.iter().find(|(path, _)| path.as_slice() == key)?;
    let (&primal, slots) = lanes.split_first()?;
    // Each base already points to the requested field with
    // all runtime indices set to zero. Check each dimension
    // before adding its stride, including struct padding.
    let mut offset = fx.bcx.ins().iconst(fx.pointer_type, 0);
    for (position, &step) in key.iter().enumerate() {
        let RecordStep::DynamicIndex { len, stride } = step else { continue };
        // Shared records have one leading dereference.
        let PlaceElem::Index(local) = p.projection[position + 1] else { return None };
        let index = locals[local.index()]?.0;
        let bound = fx.bcx.ins().iconst(fx.pointer_type, len as i64);
        let ok = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, index, bound);
        require_slice_bounds(fx, ok, index, bound);
        let scale = fx.bcx.ins().iconst(fx.pointer_type, stride as i64);
        let delta = fx.bcx.ins().imul(index, scale);
        offset = fx.bcx.ins().iadd(offset, delta);
    }
    let addr = fx.bcx.ins().iadd(primal, offset);
    let shadows = slots.iter().map(|&ptr| fx.bcx.ins().iadd(ptr, offset)).collect();
    Some((addr, shadows))
}

fn slice_record_places<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, p: Place<'tcx>,
    locals: &[Option<ScalarValue>], ty: Ty<'tcx>, slices: &[(Value, Value)],
) -> Option<Vec<CPlace<'tcx>>> {
    let ty::Ref(_, target, m) = *body.local_decls[p.local].ty.kind() else { return None };
    let ty::Slice(row) = *target.kind() else { return None };
    let (&primal, lanes) = slices.split_first()?;
    if m.is_mut() { return None; }
    // A Boolean flag or integer coefficient belongs only to the
    // primal. A branch controlled by a flag can skip the float field
    // entirely, including all reads and bounds checks on its shadows.
    let lanes = if counters::integer(ty) || ty == fx.tcx.types.bool {
        &[][..]
    } else if native_float(ty) {
        lanes
    } else { return None };
    let [PlaceElem::Deref, subscript, path @ ..] = p.projection.as_ref() else { return None };
    if path.len() > 8 { return None; }
    let index = match *subscript {
        PlaceElem::Index(local) => locals[local.index()]?.0,
        PlaceElem::ConstantIndex { offset, from_end: false, .. } =>
            fx.bcx.ins().iconst(fx.pointer_type, offset as i64),
        _ => return None,
    };
    let layout = fx.layout_of(row);
    let mut selected = std::iter::once(&primal).chain(lanes).map(|&slice| {
        let addr = slice_address(fx, slice, index, layout.size.bytes() as i64);
        CPlace::for_ptr(Pointer::new(addr), layout)
    }).collect::<Vec<_>>();
    let mut current = row;
    for step in path {
        if !record_type(current) { return None; }
        if let PlaceElem::Field(field, member) = *step {
            for place in &mut selected { *place = place.place_field(fx, field); }
            current = member;
            continue;
        }
        let ty::Array(elem, n) = *current.kind() else { return None };
        let len = n.try_to_target_usize(fx.tcx)?;
        let col = match *step {
            PlaceElem::Index(local) => locals[local.index()]?.0,
            PlaceElem::ConstantIndex { offset, from_end, .. } => {
                let pos = if from_end { len.checked_sub(offset)? } else { offset };
                fx.bcx.ins().iconst(fx.pointer_type, pos as i64)
            }
            _ => return None,
        };
        // Arrays have the same length in every lane.
        let bound = fx.bcx.ins().iconst(fx.pointer_type, len as i64);
        let ok = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, col, bound);
        require_slice_bounds(fx, ok, col, bound);
        for place in &mut selected { *place = place.place_index(fx, col); }
        current = elem;
    }
    (current == ty).then_some(selected)
}

fn read<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>,
    locals: &[Option<ScalarValue>], fields: &[RefFields], graph: &mut Graph,
    op: &Operand<'tcx>, ty: Ty<'tcx>,
) -> Option<ScalarValue> {
    if op.ty(body, fx.tcx) != ty {
        return None;
    }
    if let Some(p) = op.place() {
        // A float pair local holds the input of a checked sin_cos call.
        // Ordinary tuple arguments use record fields, never this path.
        if p.local.index() > body.arg_count
            && let [PlaceElem::Field(index, _)] = p.projection.as_ref()
            && trig_pair_type(body.local_decls[p.local].ty, ty)
        {
            let name = match index.index() { 0 => "sin", 1 => "cos", _ => return None };
            let input = locals[p.local.index()]?;
            let single = ty == fx.tcx.types.f32;
            return math(fx, graph, name, single, &[input]);
        }
        // An argument of type (integer, bool) is a user tuple, not
        // the temporary produced by checked arithmetic.
        if p.local.index() > body.arg_count && counters::integer(ty)
            && counters::checked_field(fx.tcx, body, p, 0)
        {
            return locals[p.local.index()];
        }
        if let Some(record) = fields.get(p.local.index()) && let Some(keys) = &record.keys {
            let key = record_field(fx, body, p, ty)?;
            if dynamic_path(&key) {
                let (addr, shadows) = array_field_addresses(fx, record, &key, p, locals)?;
                return indirect_scalar(fx, graph, ty, addr, shadows);
            }
            return record.values.get(keys.iter().position(|k| k == &key)?).copied();
        }
        if let Some(record) = fields.get(p.local.index())
            && let ty::Ref(_, target, _) = *body.local_decls[p.local].ty.kind()
            && let ty::Slice(row) = *target.kind()
            && record_type(row)
        {
            let selected = slice_record_places(fx, body, p, locals, ty, &record.slices)?;
            let (primal, lanes) = selected.split_first()?;
            let addr = primal.to_ptr().get_addr(fx);
            let shadows = lanes.iter().map(|s| s.to_ptr().get_addr(fx)).collect();
            return indirect_scalar(fx, graph, ty, addr, shadows);
        }
        // Raw pointers may be null on unselected paths. Create a node
        // only at the dereference and defer shadow access to reverse mode.
        if matches!(&p.projection[..], [PlaceElem::Deref])
            && matches!(*body.local_decls[p.local].ty.kind(), ty::RawPtr(t, _) if t == ty)
            && let Some(shadow) = fields.get(p.local.index()).and_then(|f| f.raw_shadow)
                .or_else(|| fields.get(box_pointer(body, p.local, ty)?.index())?.raw_shadow)
        {
            let addr = locals[p.local.index()]?.0;
            let layout = fx.layout_of(ty);
            check_shadow(fx, shadow, layout.align.bytes() as i64);
            let slot = CPlace::for_ptr(Pointer::new(addr), layout);
            let input = graph.input(slot.to_cvalue(fx).load_scalar(fx));
            let ty::Float(format) = *ty.kind() else { return None };
            graph.1.push(IndirectInput { node: input.1.unwrap(), format, shadows: vec![shadow] });
            return Some(input);
        }
        if p.local.index() > body.arg_count && matches!(&p.projection[..], [PlaceElem::Deref])
            && shared_scalar(body.local_decls[p.local].ty, ty)
        {
            return locals[p.local.index()];
        }
        // A copied local array shares the original derivative nodes.
        if p.local.index() > body.arg_count && let [projection] = &p.projection[..] {
            let n = match *projection {
                PlaceElem::Index(local) => index_local(fx, body, local)?,
                PlaceElem::ConstantIndex { offset, from_end: false, .. } => offset,
                _ => return None,
            };
            return fields.get(p.local.index())?.values.get(usize::try_from(n).ok()?).copied();
        }
        // The reference and every shadow field use Rust's actual layout.
        if p.projection.len() == 2 && matches!(p.projection[0], PlaceElem::Deref) {
            let record = fields.get(p.local.index())?;
            if let Some((&primal, slots)) = record.slices.split_first() {
                let index = match p.projection[1] {
                    PlaceElem::Index(local) => locals[local.index()]?.0,
                    PlaceElem::ConstantIndex { offset, from_end: false, .. } =>
                        fx.bcx.ins().iconst(fx.pointer_type, offset as i64),
                    _ => return None,
                };
                return indexed_input(fx, graph, ty, primal, slots, index);
            }
            let values = &record.values;
            let index = match p.projection[1] {
                PlaceElem::Field(index, _) => index.index(),
                PlaceElem::Index(local) => {
                    if let Some(n) = index_local(fx, body, local) {
                        return values.get(usize::try_from(n).ok()?).copied();
                    }
                    // Safe indexing is dominated by the primal bounds assert.
                    // Mask inactive edges, even for a non-finite seed.
                    let n = locals[local.index()]?.0;
                    let mut result = *values.first()?;
                    let single = ty == fx.tcx.types.f32;
                    let bits = fx.bcx.ins().iconst(if single { types::I32 } else { types::I64 }, 0);
                    let zero = codegen_bitcast(fx, if single { types::F32 } else { types::F64 }, bits);
                    for (i, &field) in values.iter().enumerate().skip(1) {
                        let take = fx.bcx.ins().icmp_imm_u(IntCC::Equal, n, i as i64);
                        let keep = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, n, i as i64);
                        let value = fx.bcx.ins().select(take, field.0, result.0);
                        result = graph.record(value,
                            field.edge(Weight::Selected { enabled: take, zero }),
                            result.edge(Weight::Selected { enabled: keep, zero }), None);
                    }
                    return Some(result);
                }
                PlaceElem::ConstantIndex { offset, from_end, .. } => {
                    let n = usize::try_from(offset).ok()?;
                    if from_end { values.len().checked_sub(n)? } else { n }
                }
                _ => return None,
            };
            return values.get(index).copied();
        }
        // A reference input is stored as its loaded scalar.
        // Reject aliases and arbitrary projections, including nested derefs.
        if !p.projection.is_empty() && !(p.local.index() <= body.arg_count
            && p.projection.len() == 1 && matches!(p.projection[0], PlaceElem::Deref)
            && matches!(*body.local_decls[p.local].ty.kind(), ty::Ref(_, t, _) if t == ty))
        {
            return None;
        }
        return locals[p.local.index()];
    }
    op.constant()?;
    Some(ScalarValue(codegen_operand(fx, op).load_scalar(fx), None))
}

// The usual coefficient n*x^(n-1) can overflow or underflow before
// meeting the seed. For small integral powers only, retry exceptional
// coefficients by applying each multiplication or division directly to
// the seed. Use quarter powers for eligible remaining exponents.
fn power_seed(
    fx: &mut FunctionCx<'_, '_, '_>, d: Value, factor: Value, x: Value, n: Value,
) -> Value {
    let ty = fx.bcx.func.dfg.value_type(x);
    let single = ty == types::F32;
    let smallest = if single { fx.bcx.ins().f32const(f32::MIN_POSITIVE) }
        else { fx.bcx.ins().f64const(f64::MIN_POSITIVE) };
    let infinity = if single { fx.bcx.ins().f32const(f32::INFINITY) }
        else { fx.bcx.ins().f64const(f64::INFINITY) };
    let magnitude = fx.bcx.ins().fabs(factor);
    let tiny = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, smallest);
    let huge = fx.bcx.ins().fcmp(FloatCC::Equal, magnitude, infinity);
    let exceptional = fx.bcx.ins().bor(tiny, huge);
    let direct = fx.bcx.ins().fmul(d, factor);
    let check = fx.bcx.create_block();
    let header = fx.bcx.create_block();
    let finish = fx.bcx.create_block();
    let join = fx.bcx.create_block();
    let result = fx.bcx.append_block_param(join, ty);
    fx.bcx.ins().brif(exceptional, check, &[], join, &[direct.into()]);

    fx.bcx.switch_to_block(check);
    let integer = fx.bcx.ins().fcvt_to_sint_sat(types::I32, n);
    let rounded = fx.bcx.ins().fcvt_from_sint(ty, integer);
    let exact = fx.bcx.ins().fcmp(FloatCC::Equal, rounded, n);
    let offset = fx.bcx.ins().iadd_imm_s(integer, 16);
    let small = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThanOrEqual, offset, 32);
    let integral = fx.bcx.ins().band(small, exact);
    // n=0 has a disabled edge, n=1 has a constant unit derivative.
    let needs_power = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThan, integer, 1);
    let retry = fx.bcx.ins().band(integral, needs_power);
    let remaining = fx.bcx.ins().iadd_imm_s(integer, -1);
    let reciprocal = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, remaining, 0);
    let count = fx.bcx.ins().iabs(remaining);
    let left = fx.bcx.append_block_param(header, types::I32);
    let seed = fx.bcx.append_block_param(header, ty);
    // Scale the seed first to keep the final operation from magnifying
    // subnormal rounding, unless this product would itself overflow.
    let scaled = fx.bcx.ins().fmul(d, n);
    let absolute = fx.bcx.ins().fabs(scaled);
    let early = fx.bcx.ins().fcmp(FloatCC::LessThan, absolute, infinity);
    let start = fx.bcx.ins().select(early, scaled, d);
    let large = fx.bcx.create_block();
    fx.bcx.ins().brif(retry, header, &[count.into(), start.into()], large, &[]);

    // Scale larger integral powers and positive-base fractional powers
    // without an unbounded loop. Bound |n| below 2^24 so powi's integer
    // input and its predecessor are exact in either float type.
    fx.bcx.switch_to_block(large);
    let magnitude = fx.bcx.ins().iabs(integer);
    let bounded = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, magnitude, 1 << 24);
    let abs_x = fx.bcx.ins().fabs(x);
    let zero = if single { fx.bcx.ins().f32const(0.) } else { fx.bcx.ins().f64const(0.) };
    let positive = fx.bcx.ins().fcmp(FloatCC::GreaterThan, x, zero);
    let eligible = fx.bcx.ins().bor(exact, positive);
    let eligible = fx.bcx.ins().band(eligible, bounded);
    let magnitude_n = fx.bcx.ins().fabs(n);
    let active = fx.bcx.ins().fcmp(FloatCC::GreaterThan, magnitude_n, zero);
    let eligible = fx.bcx.ins().band(eligible, active);
    let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, abs_x, infinity);
    let nonzero = fx.bcx.ins().fcmp(FloatCC::GreaterThan, abs_x, zero);
    let regular = fx.bcx.ins().band(finite, nonzero);
    let split = fx.bcx.ins().band(eligible, regular);
    let slow = fx.bcx.create_block();
    fx.bcx.ins().brif(split, slow, &[], join, &[direct.into()]);

    fx.bcx.switch_to_block(slow);
    let quarter = if single { fx.bcx.ins().f32const(0.25) } else { fx.bcx.ins().f64const(0.25) };
    let one = if single { fx.bcx.ins().f32const(1.) } else { fx.bcx.ins().f64const(1.) };
    let previous = fx.bcx.ins().fsub(n, one);
    let exponent = fx.bcx.ins().fmul(previous, quarter);
    let abi = AbiParam::new(ty);
    let root = fx.lib_call(if single { "powf" } else { "pow" },
                           vec![abi, abi], vec![abi], &[abs_x, exponent])[0];
    // Keep zero seeds finite even for very large powers. Use the sign
    // of the original coefficient for odd powers of negative inputs.
    let cap = if single { fx.bcx.ins().f32const(1e30) } else { fx.bcx.ins().f64const(1e300) };
    let huge = fx.bcx.ins().fcmp(FloatCC::GreaterThan, root, cap);
    let repeat = fx.bcx.ins().select(huge, cap, root);
    let term = fx.bcx.ins().fmul(n, repeat);
    let first = fx.bcx.ins().fcopysign(term, factor);
    // For a tiny exponent, n * repeat may vanish before the first
    // multiplication. Combine n with the seed if that stays normal.
    let small_n = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude_n, one);
    let normal = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, absolute, smallest);
    let normal_scale = fx.bcx.ins().band(early, normal);
    let pre_scale = fx.bcx.ins().band(small_n, normal_scale);
    let power_seed = fx.bcx.ins().select(pre_scale, scaled, d);
    let first = fx.bcx.ins().select(pre_scale, repeat, first);
    let value = Weight::Exponential { first, repeat }.apply(fx, power_seed);
    fx.bcx.ins().jump(join, &[value.into()]);

    fx.bcx.switch_to_block(header);
    let product = fx.bcx.ins().fmul(seed, x);
    let quotient = fx.bcx.ins().fdiv(seed, x);
    let next = fx.bcx.ins().select(reciprocal, quotient, product);
    let rest = fx.bcx.ins().iadd_imm_s(left, -1);
    let more = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThan, left, 1);
    fx.bcx.ins().brif(more, header, &[rest.into(), next.into()], finish, &[]);
    fx.bcx.switch_to_block(finish);
    let late = fx.bcx.ins().fmul(next, n);
    let answer = fx.bcx.ins().select(early, next, late);
    fx.bcx.ins().jump(join, &[answer.into()]);
    fx.bcx.switch_to_block(join);
    result
}

// Keep the exponent integral throughout the power evaluation. Converting
// to f32 first would lose the parity of odd exponents above 2^24.
fn power(
    fx: &mut FunctionCx<'_, '_, '_>, graph: &mut Graph, x: ScalarValue, n: Value, single: bool,
) -> ScalarValue {
    let (name, ty, int) = if single {
        ("__powisf2", types::F32, types::I32)
    } else {
        ("__powidf2", types::F64, types::I64)
    };
    let pow = |fx: &mut FunctionCx<'_, '_, '_>, exponent| {
        let args = vec![AbiParam::new(ty), lib_call_arg_param(fx.tcx, types::I32, true)];
        fx.lib_call(name, args, vec![AbiParam::new(ty)], &[x.0, exponent])[0]
    };
    let y = pow(fx, n);
    if x.1.is_none() {
        return ScalarValue(y, None);
    }
    // For MIN, x^(n-1) is x^n / x. Never feed a wrapped exponent to
    // the libcall. For zero, the differential is identically zero.
    let minimum = fx.bcx.ins().iconst(types::I32, i32::MIN as i64);
    let min = fx.bcx.ins().icmp(IntCC::Equal, n, minimum);
    let nonzero = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, n, 0);
    let zero_i = fx.bcx.ins().iconst(types::I32, 0);
    let one_i = fx.bcx.ins().iconst(types::I32, 1);
    let safe = fx.bcx.ins().select(min, one_i, n);
    let prior = fx.bcx.ins().isub(safe, one_i);
    let exponent = fx.bcx.ins().select(nonzero, prior, zero_i);
    let p = pow(fx, exponent);
    let numerator = fx.bcx.ins().select(min, y, p);
    let one = fx.bcx.ins().fcvt_from_sint(ty, one_i);
    let divisor = fx.bcx.ins().select(min, x.0, one);
    let previous = fx.bcx.ins().fdiv(numerator, divisor);
    let scale = fx.bcx.ins().fcvt_from_sint(ty, n);
    let factor = fx.bcx.ins().fmul(scale, previous);
    let bits = fx.bcx.ins().iconst(int, 0);
    let zero = codegen_bitcast(fx, ty, bits);
    graph.record(y, x.edge(Weight::Power { factor, nonzero, zero, base: (x.0, scale) }), None, None)
}

// Float methods may expand to foreign functions. Verify both the
// defining crate and its compiler language item. Never substitute a
// local extern declaration, a user helper or a same-named crate.
fn standard_math(tcx: TyCtxt<'_>, id: DefId, single: bool) -> Option<&'static str> {
    if id.is_local() || !tcx.is_foreign_item(id) { return None; }
    if tcx.lang_items().sized_trait()?.krate == id.krate
        && tcx.crate_name(id.krate).as_str() == "core"
    {
        return match (single, tcx.item_name(id).as_str()) {
            (true, "cbrtf") | (false, "cbrt") => Some("cbrt"),
            (true, "fdimf") | (false, "fdim") => Some("fdim"),
            _ => None,
        };
    }
    if tcx.lang_items().start_fn()?.krate != id.krate
        || tcx.crate_name(id.krate).as_str() != "std"
    {
        return None;
    }
    match (single, tcx.item_name(id).as_str()) {
        (true, "erff") | (false, "erf") => Some("erf"),
        (true, "erfcf") | (false, "erfc") => Some("erfc"),
        (true, "atan2f") | (false, "atan2") => Some("atan2"),
        (true, "hypotf") | (false, "hypot") => Some("hypot"),
        (true, "atanf") | (false, "atan") => Some("atan"),
        (true, "asinf") | (false, "asin") => Some("asin"),
        (true, "acosf") | (false, "acos") => Some("acos"),
        (true, "asinhf") | (false, "asinh") => Some("asinh"),
        (true, "acoshf") | (false, "acosh") => Some("acosh"),
        (true, "tanf") | (false, "tan") => Some("tan"),
        (true, "tanhf") | (false, "tanh") => Some("tanh"),
        (true, "sinhf") | (false, "sinh") => Some("sinh"),
        (true, "coshf") | (false, "cosh") => Some("cosh"),
        (true, "log1pf") | (false, "log1p") => Some("log1p"),
        (true, "expm1f") | (false, "expm1") => Some("expm1"),
        _ => None,
    }
}

fn core_float_method<'tcx>(
    tcx: TyCtxt<'tcx>, method: DefId, ty: Ty<'tcx>,
) -> Option<rustc_span::Symbol> {
    if method.is_local() || !matches!(*ty.kind(), ty::Float(FloatTy::F32 | FloatTy::F64))
        || tcx.lang_items().sized_trait()?.krate != method.krate
        || tcx.crate_name(method.krate).as_str() != "core"
    {
        return None;
    }
    let owner = tcx.inherent_impl_of_assoc(method)?;
    if tcx.type_of(owner).instantiate_identity().skip_norm_wip() != ty { return None; }
    tcx.opt_item_name(method)
}

// Non-inlined is_normal and is_subnormal go through FpCategory. Compare
// unsigned magnitudes so signaling NaNs and subnormals need no float ops.
fn float_magnitude(fx: &mut FunctionCx<'_, '_, '_>, x: Value) -> (Value, i64, i64) {
    let (bits, mask, min, inf) = if fx.bcx.func.dfg.value_type(x) == types::F32 {
        (types::I32, i32::MAX as i64, f32::MIN_POSITIVE.to_bits() as i64, f32::INFINITY.to_bits() as i64)
    } else {
        (types::I64, i64::MAX, f64::MIN_POSITIVE.to_bits() as i64, f64::INFINITY.to_bits() as i64)
    };
    let raw = codegen_bitcast(fx, bits, x);
    let mask = fx.bcx.ins().iconst(bits, mask);
    let magnitude = fx.bcx.ins().band(raw, mask);
    (magnitude, min, inf)
}

fn normality(fx: &mut FunctionCx<'_, '_, '_>, x: Value, normal: bool) -> Value {
    let (magnitude, min, inf) = float_magnitude(fx, x);
    let (lo, hi) = if normal { (min, inf) } else { (1, min) };
    let above = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThanOrEqual, magnitude, lo);
    let below = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, magnitude, hi);
    fx.bcx.ins().band(above, below)
}

// Get discriminants from rustc; FpCategory has no stable integer encoding.
fn category_tags<'tcx>(tcx: TyCtxt<'tcx>, ty: Ty<'tcx>) -> Option<[u128; 5]> {
    let ty::Adt(def, _) = *ty.kind() else { return None };
    if !def.is_enum() || def.did().is_local() || def.variants().len() != 5
        || tcx.lang_items().sized_trait()?.krate != def.did().krate
        || tcx.item_name(def.did()).as_str() != "FpCategory"
    {
        return None;
    }
    let mut tags = [None; 5];
    for (idx, v) in def.variants().iter_enumerated() {
        let i = match v.name.as_str() {
            "Nan" => 0, "Infinite" => 1, "Zero" => 2, "Subnormal" => 3, "Normal" => 4,
            _ => return None,
        };
        tags[i] = Some(ty.discriminant_for_variant(tcx, idx)?.val);
    }
    Some([tags[0]?, tags[1]?, tags[2]?, tags[3]?, tags[4]?])
}

fn category_ref<'tcx>(tcx: TyCtxt<'tcx>, ty: Ty<'tcx>) -> Option<Ty<'tcx>> {
    let ty::Ref(_, target, mutability) = *ty.kind() else { return None };
    if mutability.is_mut() { return None; }
    category_tags(tcx, target)?;
    Some(target)
}

// PartialEq takes shared borrows. Local borrows carry the existing
// discriminant; promoted constants still have their actual enum layout.
fn category_operand<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>,
    locals: &[Option<ScalarValue>], op: &Operand<'tcx>,
) -> Option<Value> {
    let category = category_ref(fx.tcx, op.ty(body, fx.tcx))?;
    if let Some(local) = op.place().and_then(|p| p.as_local()) {
        if local.index() <= body.arg_count { return None; }
        return Some(locals[local.index()]?.0);
    }
    op.constant()?;
    let addr = codegen_operand(fx, op).load_scalar(fx);
    let place = CPlace::for_ptr(Pointer::new(addr), fx.layout_of(category));
    let value = place.to_cvalue(fx).load_scalar(fx);
    let repr = fx.bcx.func.dfg.value_type(value);
    if repr == fx.pointer_type {
        Some(value)
    } else if repr.bits() < fx.pointer_type.bits() {
        Some(fx.bcx.ins().uextend(fx.pointer_type, value))
    } else {
        None
    }
}

fn classify_float(fx: &mut FunctionCx<'_, '_, '_>, x: Value, tags: [u128; 5]) -> Value {
    let (magnitude, min, inf) = float_magnitude(fx, x);
    let [nan, infinite, zero, sub, normal] =
        tags.map(|tag| fx.bcx.ins().iconst(fx.pointer_type, tag as i64));
    let empty = fx.bcx.ins().icmp_imm_u(IntCC::Equal, magnitude, 0);
    let small = fx.bcx.ins().select(empty, zero, sub);
    let tiny = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, magnitude, min);
    let finite = fx.bcx.ins().select(tiny, small, normal);
    let exceptional = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThanOrEqual, magnitude, inf);
    let exact = fx.bcx.ins().icmp_imm_u(IntCC::Equal, magnitude, inf);
    let special = fx.bcx.ins().select(exact, infinite, nan);
    fx.bcx.ins().select(exceptional, special, finite)
}

// Keep core's own bound checks and panic behavior. The derivative follows
// strict comparisons, so ties and unordered inputs stay on the input edge.
fn float_clamp<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, graph: &mut Graph, item: Ty<'tcx>, ty: Ty<'tcx>,
    args: &[ScalarValue], span: Span,
) -> Option<ScalarValue> {
    let [x, low, high] = args else { return None };
    let tcx = fx.tcx;
    let ty::FnDef(method, _) = *item.kind() else { return None };
    if core_float_method(tcx, method, ty)?.as_str() != "clamp" { return None; }
    let instance = resolve_item(fx, item)?;
    if instance.def_id() != method { return None; }
    let callee = fx.get_function_ref(instance);
    let sig = &fx.bcx.func.dfg.signatures[fx.bcx.func.dfg.ext_funcs[callee].signature];
    let float = fx.clif_type(ty)?;
    if sig.params.len() != 3 || sig.params.iter().any(|p| p.value_type != float)
        || sig.returns.len() != 1 || sig.returns[0].value_type != float
    {
        return None;
    }
    let out = crate::abi::codegen_call_with_unwind_action(fx, span,
        crate::abi::CallTarget::Direct(callee), mir::UnwindAction::Continue,
        &[x.0, low.0, high.0], None);
    let zero = if float == types::F32 { fx.bcx.ins().f32const(0.) }
        else { fx.bcx.ins().f64const(0.) };
    let below = fx.bcx.ins().fcmp(FloatCC::LessThan, x.0, low.0);
    let above = fx.bcx.ins().fcmp(FloatCC::GreaterThan, x.0, high.0);
    let keep_low = fx.bcx.ins().icmp_imm_u(IntCC::Equal, below, 0);
    let keep_high = fx.bcx.ins().icmp_imm_u(IntCC::Equal, above, 0);
    let selected = |enabled| Weight::Selected { enabled, zero };
    let first = graph.node(x.edge(selected(keep_low)), low.edge(selected(below)), None);
    Some(graph.record(out[0], first.map(|i| (i, selected(keep_high))),
        high.edge(selected(above)), None))
}

fn math(
    fx: &mut FunctionCx<'_, '_, '_>, graph: &mut Graph, name: &str, single: bool, args: &[ScalarValue],
) -> Option<ScalarValue> {
    use Weight::*;
    if let [x, sign] = args && matches!(name, "copysignf32" | "copysignf64") {
        // Use sign bits even for signed zero and NaNs. The sign operand
        // controls the selected branch and contributes no tangent.
        let y = fx.bcx.ins().fcopysign(x.0, sign.0);
        let bits = if single { types::I32 } else { types::I64 };
        let a = codegen_bitcast(fx, bits, x.0);
        let b = codegen_bitcast(fx, bits, sign.0);
        let diff = fx.bcx.ins().bxor(a, b);
        let negate = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, diff, 0);
        return Some(graph.record(y, x.edge(CopySign { negate }), None, None));
    }
    // Match the pinned backend's ordinary scalar lowering for relaxed
    // arithmetic. Neither intrinsic family requires reassociation.
    if let [a, b] = args {
        let op = match name {
            "fadd_fast" | "fadd_algebraic" => Some(BinOp::Add),
            "fsub_fast" | "fsub_algebraic" => Some(BinOp::Sub),
            "fmul_fast" | "fmul_algebraic" => Some(BinOp::Mul),
            "fdiv_fast" | "fdiv_algebraic" => Some(BinOp::Div),
            "frem_fast" | "frem_algebraic" => Some(BinOp::Rem),
            _ => None,
        };
        if let Some(op) = op {
            return binary(fx, graph, op, *a, *b);
        }
    }
    if let [a, b, c] = args && matches!(name,
        "fma" | "fmaf32" | "fmaf64" | "fmuladd" | "fmuladdf32" | "fmuladdf64")
    {
        // Keep the primal fused, even when a*b would overflow or round.
        let y = fx.bcx.ins().fma(a.0, b.0, c.0);
        if b.1.is_none() {
            return Some(graph.record(y, a.edge(FusedProduct(b.0)), c.edge(Unit), None));
        }
        if a.1.is_none() {
            return Some(graph.record(y, b.edge(FusedProduct(a.0)), c.edge(Unit), None));
        }
        let product = graph.node(a.edge(Product(b.0)), b.edge(Product(a.0)), None);
        return Some(graph.record(y, product.map(|i| (i, Unit)), c.edge(Unit), None));
    }
    let constant = |fx: &mut FunctionCx<'_, '_, '_>, value: f64| {
        if single {
            let bits = fx.bcx.ins().iconst(types::I32, (value as f32).to_bits() as i64);
            codegen_bitcast(fx, types::F32, bits)
        } else {
            let bits = fx.bcx.ins().iconst(types::I64, value.to_bits() as i64);
            codegen_bitcast(fx, types::F64, bits)
        }
    };
    let abi = AbiParam::new(if single { types::F32 } else { types::F64 });
    if let [a, b] = args && name == "fdim" {
        let y = fx.lib_call(if single { "fdimf" } else { "fdim" },
                            vec![abi, abi], vec![abi], &[a.0, b.0])[0];
        // abs_sub has a flat branch for a <= b, including equal infinities.
        // Disable the whole difference there, even with nonfinite seeds.
        let positive = fx.bcx.ins().fcmp(FloatCC::GreaterThan, a.0, b.0);
        let nan = fx.bcx.ins().fcmp(FloatCC::NotEqual, y, y);
        let enabled = fx.bcx.ins().bor(positive, nan);
        let zero = constant(fx, 0.);
        let one = constant(fx, 1.);
        let slope = fx.bcx.ins().select(nan, y, one);
        let difference = graph.node(a.edge(Product(slope)), b.edge(NegativeProduct(slope)), None);
        return Some(graph.record(y, difference.map(|i| (i, Selected { enabled, zero })), None, None));
    }
    if let [a, b] = args && matches!(name, "hypot" | "atan2") {
        let radius = name == "hypot";
        let symbol = match (radius, single) {
            (true, true) => "hypotf", (true, false) => "hypot",
            (false, true) => "atan2f", (false, false) => "atan2",
        };
        let y = fx.lib_call(symbol, vec![abi, abi], vec![abi], &[a.0, b.0])[0];
        if a.1.is_none() && b.1.is_none() {
            return Some(ScalarValue(y, None));
        }
        // Normalize before squaring: the partials can be finite even
        // when hypot overflows or both unscaled squares underflow.
        let aa = fx.bcx.ins().fabs(a.0);
        let ab = fx.bcx.ins().fabs(b.0);
        let larger = fx.bcx.ins().fcmp(FloatCC::GreaterThan, aa, ab);
        let scale = fx.bcx.ins().select(larger, aa, ab);
        let u = fx.bcx.ins().fdiv(a.0, scale);
        let v = fx.bcx.ins().fdiv(b.0, scale);
        let uu = fx.bcx.ins().fmul(u, u);
        let vv = fx.bcx.ins().fmul(v, v);
        let sum = fx.bcx.ins().fadd(uu, vv);
        let divisor = if radius { fx.bcx.ins().sqrt(sum) } else { sum };
        let du = fx.bcx.ins().fdiv(u, divisor);
        let dv = fx.bcx.ins().fdiv(v, divisor);
        let weight = |factor, coordinate| Polar { factor, coordinate, scale, angular: !radius };
        return Some(if radius {
            graph.record(y, a.edge(weight(du, a.0)), b.edge(weight(dv, b.0)), None)
        } else {
            // atan2(y, x) takes y first.
            let negative = fx.bcx.ins().fneg(du);
            let coordinate = fx.bcx.ins().fneg(a.0);
            graph.record(y, a.edge(weight(dv, b.0)), b.edge(weight(negative, coordinate)), None)
        });
    }
    if let [a, b] = args && matches!(name, "minimumf32" | "minimumf64" | "maximumf32" | "maximumf64") {
        // IEEE minimum and maximum propagate NaNs and order -0 below
        // +0. Compare the returned bits so opposite zeros are distinct.
        // NaN payloads may change, so handle an incoming NaN explicitly.
        let value = if matches!(name, "minimumf32" | "minimumf64") {
            fx.bcx.ins().fmin(a.0, b.0)
        } else {
            fx.bcx.ins().fmax(a.0, b.0)
        };
        let bits = if single { types::I32 } else { types::I64 };
        let result = codegen_bitcast(fx, bits, value);
        let rhs = codegen_bitcast(fx, bits, b.0);
        let same = fx.bcx.ins().icmp(IntCC::Equal, result, rhs);
        let nan = fx.bcx.ins().fcmp(FloatCC::NotEqual, b.0, b.0);
        let right = fx.bcx.ins().bor(same, nan);
        let left = fx.bcx.ins().icmp_imm_u(IntCC::Equal, right, 0);
        let zero = constant(fx, 0.);
        return Some(graph.record(value, a.edge(Selected { enabled: left, zero }),
                                 b.edge(Selected { enabled: right, zero }), None));
    }
    let comparison = match name {
        "minimum_number_nsz_f32" | "minimum_number_nsz_f64" => Some(FloatCC::GreaterThanOrEqual),
        "maximum_number_nsz_f32" | "maximum_number_nsz_f64" => Some(FloatCC::LessThanOrEqual),
        _ => None,
    };
    if let ([a, b], Some(cc)) = (args, comparison) {
        // Follow the same operand as codegen_float_min/max, including ties
        // and NaNs. Mask the seed before accumulation to avoid 0 * infinity.
        let nan = fx.bcx.ins().fcmp(FloatCC::NotEqual, a.0, a.0);
        let ordered = fx.bcx.ins().fcmp(cc, a.0, b.0);
        let right = fx.bcx.ins().bor(nan, ordered);
        let left = fx.bcx.ins().icmp_imm_u(IntCC::Equal, right, 0);
        let value = fx.bcx.ins().select(right, b.0, a.0);
        let zero = constant(fx, 0.);
        return Some(graph.record(value, a.edge(Selected { enabled: left, zero }),
                                 b.edge(Selected { enabled: right, zero }), None));
    }
    if let [x, n] = args && matches!(name, "powf" | "powf32" | "powf64") {
        let pow = |fx: &mut FunctionCx<'_, '_, '_>, exponent| {
            fx.lib_call(if single { "powf" } else { "pow" }, vec![abi, abi], vec![abi], &[x.0, exponent])[0]
        };
        let y = pow(fx, n.0);
        let zero = constant(fx, 0.);
        let one = constant(fx, 1.);
        let base = x.1.map(|index| {
            let nonzero = fx.bcx.ins().fcmp(FloatCC::NotEqual, n.0, zero);
            let prior = fx.bcx.ins().fsub(n.0, one);
            // Preserve parity when n-1 is outside the exact integer range.
            let magnitude = fx.bcx.ins().fabs(n.0);
            let limit = constant(fx, if single { 16777216. } else { 9007199254740992. });
            let large = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, magnitude, limit);
            // Every finite exponent at or above the precision limit in
            // magnitude is even. At signed zero and infinity, x^(n-1)
            // has the magnitude of x^n and the sign of x. Dividing by
            // the base would form 0/0 or infinity/infinity.
            let infinity = constant(fx, f64::INFINITY);
            let finite_n = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, infinity);
            let absolute = fx.bcx.ins().fabs(x.0);
            let infinite = fx.bcx.ins().fcmp(FloatCC::Equal, absolute, infinity);
            let is_zero = fx.bcx.ins().fcmp(FloatCC::Equal, absolute, zero);
            let endpoint = fx.bcx.ins().bor(is_zero, infinite);
            let even = fx.bcx.ins().band(large, finite_n);
            let special = fx.bcx.ins().band(endpoint, even);
            let excluded = fx.bcx.ins().bor(special, is_zero);
            let use_ratio = fx.bcx.ins().band_not(large, excluded);
            let safe = fx.bcx.ins().select(nonzero, prior, zero);
            let previous = pow(fx, safe);
            let divisor = fx.bcx.ins().select(use_ratio, x.0, one);
            let ratio = fx.bcx.ins().fdiv(y, divisor);
            let scale = fx.bcx.ins().select(use_ratio, ratio, previous);
            let signed = fx.bcx.ins().fcopysign(y, x.0);
            let scale = fx.bcx.ins().select(special, signed, scale);
            let factor = fx.bcx.ins().fmul(n.0, scale);
            (index, Power { factor, nonzero, zero, base: (x.0, n.0) })
        });
        let exponent = n.1.map(|index| {
            // The function is constant in the exponent for 1^n and for
            // 0^n on the open positive half-line.
            let is_zero = fx.bcx.ins().fcmp(FloatCC::Equal, x.0, zero);
            let positive = fx.bcx.ins().fcmp(FloatCC::GreaterThan, n.0, zero);
            let flat = fx.bcx.ins().band(is_zero, positive);
            let other = fx.bcx.ins().fcmp(FloatCC::NotEqual, x.0, one);
            let not_flat = fx.bcx.ins().icmp_imm_u(IntCC::Equal, flat, 0);
            let nonzero = fx.bcx.ins().band(other, not_flat);
            let safe = fx.bcx.ins().select(nonzero, x.0, one);
            let log = fx.lib_call(if single { "logf" } else { "log" }, vec![abi], vec![abi], &[safe])[0];
            let factor = fx.bcx.ins().fmul(y, log);
            // If either x^n or x^n ln(x) leaves the normal range, apply
            // four quarter powers to the seed. Only positive finite bases
            // and finite exponents admit this rewrite.
            let minimum = constant(fx, if single { f32::MIN_POSITIVE as f64 } else { f64::MIN_POSITIVE });
            let infinity = constant(fx, f64::INFINITY);
            let magnitude = fx.bcx.ins().fabs(factor);
            let tiny_power = fx.bcx.ins().fcmp(FloatCC::LessThan, y, minimum);
            let tiny_factor = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, minimum);
            let tiny = fx.bcx.ins().bor(tiny_power, tiny_factor);
            let huge = fx.bcx.ins().fcmp(FloatCC::Equal, magnitude, infinity);
            let exceptional = fx.bcx.ins().bor(tiny, huge);
            let positive = fx.bcx.ins().fcmp(FloatCC::GreaterThan, x.0, zero);
            let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, x.0, infinity);
            let valid = fx.bcx.ins().band(positive, finite);
            let abs_n = fx.bcx.ins().fabs(n.0);
            let finite_n = fx.bcx.ins().fcmp(FloatCC::LessThan, abs_n, infinity);
            let valid = fx.bcx.ins().band(valid, finite_n);
            let split = fx.bcx.ins().band(valid, exceptional);
            let slow = fx.bcx.create_block();
            let join = fx.bcx.create_block();
            let first = fx.bcx.append_block_param(join, abi.value_type);
            let repeat = fx.bcx.append_block_param(join, abi.value_type);
            fx.bcx.ins().brif(split, slow, &[], join, &[factor.into(), one.into()]);
            fx.bcx.switch_to_block(slow);
            let quarter = constant(fx, 0.25);
            let exponent = fx.bcx.ins().fmul(n.0, quarter);
            let root = pow(fx, exponent);
            // Beyond this bound every nonzero finite seed overflows.
            // Keep the factors finite for either sign of a zero seed.
            let cap = constant(fx, if single { 1e30 } else { 1e300 });
            let large = fx.bcx.ins().fcmp(FloatCC::GreaterThan, root, cap);
            let root = fx.bcx.ins().select(large, cap, root);
            let term = fx.bcx.ins().fmul(root, log);
            fx.bcx.ins().jump(join, &[term.into(), root.into()]);
            fx.bcx.switch_to_block(join);
            (index, PowerExponent { first, repeat, enabled: nonzero, zero })
        });
        return Some(graph.record(y, base, exponent, None));
    }
    let [x] = args else { return None };
    let call = |fx: &mut FunctionCx<'_, '_, '_>, f32_name: &str, f64_name: &str| {
        fx.lib_call(if single { f32_name } else { f64_name }, vec![abi], vec![abi], &[x.0])[0]
    };
    // A rounding operation contributes its primal, but no tangent edge.
    // In particular an infinite seed must not turn that zero into a NaN.
    let rounded = match name {
        "floor" | "floorf32" | "floorf64" => Some(fx.bcx.ins().floor(x.0)),
        "ceil" | "ceilf32" | "ceilf64" => Some(fx.bcx.ins().ceil(x.0)),
        "trunc" | "truncf32" | "truncf64" => Some(fx.bcx.ins().trunc(x.0)),
        "round" | "roundf32" | "roundf64" => Some(call(fx, "roundf", "round")),
        "round_ties_even" | "round_ties_even_f32" | "round_ties_even_f64" => {
            Some(fx.bcx.ins().nearest(x.0))
        }
        _ => None,
    };
    if let Some(y) = rounded {
        return Some(ScalarValue(y, None));
    }
    if name == "fabs" {
        // Follow the same sign-bit convention as copysign(x, +0), including
        // the one-sided derivatives selected by +0 and -0 at the cusp.
        let y = fx.bcx.ins().fabs(x.0);
        let bits = if single { types::I32 } else { types::I64 };
        let input = codegen_bitcast(fx, bits, x.0);
        let negate = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, input, 0);
        return Some(graph.record(y, x.edge(CopySign { negate }), None, None));
    }
    let y = match name {
        "sqrt" | "sqrtf32" | "sqrtf64" => fx.bcx.ins().sqrt(x.0),
        "exp" => call(fx, "expf", "exp"),
        "exp2" => call(fx, "exp2f", "exp2"),
        "log2" => call(fx, "log2f", "log2"),
        "log10" => call(fx, "log10f", "log10"),
        "log" => call(fx, "logf", "log"),
        "sin" => call(fx, "sinf", "sin"),
        "cos" => call(fx, "cosf", "cos"),
        "atan" => call(fx, "atanf", "atan"),
        "asin" => call(fx, "asinf", "asin"),
        "acos" => call(fx, "acosf", "acos"),
        "asinh" => call(fx, "asinhf", "asinh"),
        "acosh" => call(fx, "acoshf", "acosh"),
        "erf" => call(fx, "erff", "erf"),
        "erfc" => call(fx, "erfcf", "erfc"),
        "cbrt" => call(fx, "cbrtf", "cbrt"),
        "tan" => call(fx, "tanf", "tan"),
        "tanh" => call(fx, "tanhf", "tanh"),
        "sinh" => call(fx, "sinhf", "sinh"),
        "cosh" => call(fx, "coshf", "cosh"),
        "log1p" => call(fx, "log1pf", "log1p"),
        "expm1" => call(fx, "expm1f", "expm1"),
        _ => return None,
    };
    if x.1.is_none() {
        return Some(ScalarValue(y, None));
    }
    let (weight, divisor) = match name {
        "sqrt" | "sqrtf32" | "sqrtf64" => (Unit, Some(fx.bcx.ins().fadd(y, y))),
        "atan" | "asinh" => {
            // hypot avoids overflow in 1 + x*x. For atan, dividing
            // the seed in two steps also keeps large finite seeds useful.
            let one = constant(fx, 1.);
            let length = fx.lib_call(if single { "hypotf" } else { "hypot" },
                                     vec![abi, abi], vec![abi], &[x.0, one])[0];
            if name == "atan" { (SquaredQuotient { divisor: length, negate: false }, None) } else { (Unit, Some(length)) }
        }
        "asin" | "acos" | "acosh" => {
            let one = constant(fx, 1.);
            let left = if name == "acosh" {
                fx.bcx.ins().fsub(x.0, one)
            } else {
                fx.bcx.ins().fsub(one, x.0)
            };
            let right = fx.bcx.ins().fadd(one, x.0);
            // Factoring avoids cancellation near +/-1. Separate roots
            // keep acosh finite for large x and reject x < -1.
            let a = fx.bcx.ins().sqrt(left);
            let b = fx.bcx.ins().sqrt(right);
            let weight = if name == "acos" { Neg } else { Unit };
            (weight, Some(fx.bcx.ins().fmul(a, b)))
        }
        "erf" | "erfc" => {
            // The derivative stays nonzero well after the primal saturates.
            // Split the exponential for large inputs so a large tangent
            // can still produce a normal result in the distribution tails.
            let square = fx.bcx.ins().fmul(x.0, x.0);
            let limit = constant(fx, if single { 80. } else { 700. });
            let split = fx.bcx.ins().fcmp(FloatCC::GreaterThan, square, limit);
            let quarter = constant(fx, -0.25);
            let negative_one = constant(fx, -1.);
            let scale = fx.bcx.ins().select(split, quarter, negative_one);
            let exponent = fx.bcx.ins().fmul(square, scale);
            let e = fx.lib_call(if single { "expf" } else { "exp" },
                                vec![abi], vec![abi], &[exponent])[0];
            let coefficient = std::f64::consts::FRAC_2_SQRT_PI;
            let signed = constant(fx, if name == "erf" { coefficient } else { -coefficient });
            let first = fx.bcx.ins().fmul(e, signed);
            let one = constant(fx, 1.);
            let repeat = fx.bcx.ins().select(split, e, one);
            (Exponential { first, repeat }, None)
        }
        "cbrt" => {
            // The squared root is representable for every finite nonzero
            // input. At either signed zero the divisor is positive zero.
            let square = fx.bcx.ins().fmul(y, y);
            let three = constant(fx, 3.);
            (Unit, Some(fx.bcx.ins().fmul(three, square)))
        }
        "tan" => {
            let one = constant(fx, 1.);
            let square = fx.bcx.ins().fmul(y, y);
            (Product(fx.bcx.ins().fadd(one, square)), None)
        }
        "tanh" => {
            // 1 - tanh(x)^2 loses the whole gradient when tanh rounds
            // to +/-1. Use sech(x) = 2 exp(-|x|) / (1 + exp(-2|x|)).
            let magnitude = fx.bcx.ins().fabs(x.0);
            let negative = fx.bcx.ins().fneg(magnitude);
            let e = fx.lib_call(if single { "expf" } else { "exp" },
                                vec![abi], vec![abi], &[negative])[0];
            let twice = fx.bcx.ins().fadd(e, e);
            let square = fx.bcx.ins().fmul(e, e);
            let one = constant(fx, 1.);
            let denominator = fx.bcx.ins().fadd(one, square);
            (SquaredProduct(fx.bcx.ins().fdiv(twice, denominator)), None)
        }
        "log1p" => {
            let one = constant(fx, 1.);
            (Unit, Some(fx.bcx.ins().fadd(one, x.0)))
        }
        "exp" | "exp2" | "expm1" | "sinh" | "cosh" => {
            // A standalone exponential can underflow or overflow even when
            // the seeded derivative is finite. Apply four quarter powers
            // on those paths, retaining the original rounding elsewhere.
            let binary = name == "exp2";
            let hyperbolic = matches!(name, "sinh" | "cosh");
            let symbol = match (binary, single) {
                (true, true) => "exp2f", (true, false) => "exp2",
                (false, true) => "expf", (false, false) => "exp",
            };
            let limit = constant(fx, match (binary, single) {
                (true, true) => 120., (true, false) => 1000.,
                (false, true) => 80., (false, false) => 700.,
            });
            let magnitude = fx.bcx.ins().fabs(x.0);
            let split = fx.bcx.ins().fcmp(FloatCC::GreaterThan, magnitude, limit);
            let quarter = |fx: &mut FunctionCx<'_, '_, '_>| {
                let k = constant(fx, 0.25);
                let q = fx.bcx.ins().fmul(x.0, k);
                // Beyond four limits, even the smallest nonzero seed
                // overflows (or the largest one underflows). Bound finite
                // factors to keep signed zero seeds intact at +/-MAX.
                let abs = fx.bcx.ins().fabs(q);
                let huge = fx.bcx.ins().fcmp(FloatCC::GreaterThan, abs, limit);
                let infinity = constant(fx, f64::INFINITY);
                let finite = fx.bcx.ins().fcmp(FloatCC::LessThan, magnitude, infinity);
                let clamp = fx.bcx.ins().band(huge, finite);
                let bound = fx.bcx.ins().fcopysign(limit, x.0);
                fx.bcx.ins().select(clamp, bound, q)
            };
            let first = if name == "expm1" {
                // Adding 1 to expm1(x) loses small positive derivatives.
                let scaled = quarter(fx);
                let argument = fx.bcx.ins().select(split, scaled, x.0);
                fx.lib_call(symbol, vec![abi], vec![abi], &[argument])[0]
            } else {
                // Reuse the primal for exp and exp2. For sinh and cosh,
                // emit exactly one derivative libcall on either path.
                let slow = fx.bcx.create_block();
                let join = fx.bcx.create_block();
                let value = fx.bcx.append_block_param(join, abi.value_type);
                if hyperbolic {
                    let ordinary = fx.bcx.create_block();
                    fx.bcx.ins().brif(split, slow, &[], ordinary, &[]);
                    fx.bcx.switch_to_block(ordinary);
                    let derivative = if name == "sinh" { call(fx, "coshf", "cosh") }
                        else { call(fx, "sinhf", "sinh") };
                    fx.bcx.ins().jump(join, &[derivative.into()]);
                } else {
                    fx.bcx.ins().brif(split, slow, &[], join, &[y.into()]);
                }
                fx.bcx.switch_to_block(slow);
                let argument = quarter(fx);
                let argument = if hyperbolic { fx.bcx.ins().fabs(argument) } else { argument };
                let scaled = fx.lib_call(symbol, vec![abi], vec![abi], &[argument])[0];
                fx.bcx.ins().jump(join, &[scaled.into()]);
                fx.bcx.switch_to_block(join);
                value
            };
            let one = constant(fx, 1.);
            let repeat = fx.bcx.ins().select(split, first, one);
            let first = if binary {
                let factor = constant(fx, std::f64::consts::LN_2);
                fx.bcx.ins().fmul(first, factor)
            } else if hyperbolic {
                // At these thresholds exp(-2*abs(x)) is below half an
                // ulp of 1. Only the first quarter power carries the 1/2
                // and, for the derivative of cosh, the sign of x.
                let half = constant(fx, 0.5);
                let factor = fx.bcx.ins().fmul(first, half);
                let signed = if name == "cosh" { fx.bcx.ins().fcopysign(factor, x.0) }
                    else { factor };
                fx.bcx.ins().select(split, signed, first)
            } else { first };
            (Exponential { first, repeat }, None)
        }
        "log2" | "log10" => {
            let base = if name == "log2" { std::f64::consts::LOG2_E } else { std::f64::consts::LOG10_E };
            let ln = if name == "log2" { std::f64::consts::LN_2 } else { std::f64::consts::LN_10 };
            (Logarithm { x: x.0, factor: constant(fx, base), ln_base: constant(fx, ln) }, None)
        }
        "log" => (Unit, Some(x.0)),
        "sin" => (Product(call(fx, "cosf", "cos")), None),
        "cos" => (NegativeProduct(call(fx, "sinf", "sin")), None),
        _ => return None,
    };
    Some(graph.record(y, x.edge(weight), None, divisor))
}

// Bound both call depth and total expansion. A nonrecursive chain of
// repeated calls could otherwise expand exponentially during lowering.
struct Expansion {
    destination: Option<mir::Local>,
    ref_fields: Vec<RefFields>,
    active: Vec<DefId>,
    remaining: usize,
    graph: Graph,
}

// One deferred false edge per split. Values from the common prefix
// dominate both successors. Each leaf writes its own derivative before
// jumping to the shared exit, so inactive paths never run math calls.
struct Pending<'a, 'tcx> {
    entry: Block,
    body: &'a Body<'tcx>,
    active: Vec<DefId>,
    callers: Vec<Caller<'a, 'tcx>>,
    block: BasicBlock,
    graph: Graph,
    locals: Vec<Option<ScalarValue>>,
    predicates: Vec<Option<Value>>,
}

// A branch in a helper splits the rest of the caller as well. Saving its
// continuation keeps the complete graph connected to the original inputs.
#[derive(Clone)]
struct Caller<'a, 'tcx> {
    // Keep the callee's arithmetic width through branch suspension.
    callee_ty: Ty<'tcx>,
    body: &'a Body<'tcx>,
    resume: BasicBlock,
    destination: Local,
    locals: Vec<Option<ScalarValue>>,
    predicates: Vec<Option<Value>>,
}

struct Call<'tcx> {
    callee_ty: Ty<'tcx>,
    body: &'tcx Body<'tcx>,
    callee: DefId,
    arguments: Vec<ScalarValue>,
    destination: Local,
    resume: BasicBlock,
}

// to_bits() feeds discrete predicates. A raw bit pattern does not carry
// the floating-point input's tangent, even when a mask keeps all bits.
fn convert_float(fx: &mut FunctionCx<'_, '_, '_>, x: Value) -> Value {
    match fx.bcx.func.dfg.value_type(x) {
        types::F32 => fx.bcx.ins().fpromote(types::F64, x),
        types::F64 => fx.bcx.ins().fdemote(types::F32, x),
        _ => unreachable!(),
    }
}

fn native_float(t: Ty<'_>) -> bool {
    matches!(*t.kind(), ty::Float(FloatTy::F32 | FloatTy::F64))
}

// Mixed widths are confined to acyclic bodies with discrete control
// flow. Nested mixed-width helpers only accept scalar parameters.
fn mixed_float_body(body: &Body<'_>) -> bool {
    let result = body.local_decls[mir::RETURN_PLACE].ty;
    native_float(result)
        && body.local_decls.iter_enumerated().all(|(local, decl)| {
            native_float(decl.ty) || matches!(decl.ty.kind(), ty::Bool) || counters::integer(decl.ty)
                || matches!(decl.ty.kind(), ty::Tuple(fields) if fields.len() == 2
                    && counters::integer(fields[0]) && matches!(fields[1].kind(), ty::Bool))
                || (local.index() <= body.arg_count
                && (value_record(decl.ty) || matches!(*decl.ty.kind(), ty::Ref(_, t, m)
                    if !m.is_mut() && (record_type(t) || native_float(t)
                        || matches!(*t.kind(), ty::Slice(e) if native_float(e) || record_type(e))))))
        })
        && (body.local_decls.iter().any(|l| native_float(l.ty) && l.ty != result)
            || body.basic_blocks.iter().any(|block| block.statements.iter().any(|s|
                matches!(&s.kind, StatementKind::Assign(a)
                    if matches!(a.1, Rvalue::Cast(CastKind::FloatToFloat, ..))))))
        && body.basic_blocks.iter().all(|block| match &block.terminator().kind {
            TerminatorKind::Return | TerminatorKind::Goto { .. } | TerminatorKind::SwitchInt { .. } => true,
            TerminatorKind::Assert { msg, .. } =>
                matches!(&**msg, AssertKind::BoundsCheck { .. }) || counters::integer_assertion(msg),
            // block_effects checks the argument widths and actual callee
            // signature before admitting an intrinsic or scalar helper.
            TerminatorKind::Call { destination, target: Some(_), .. } => {
                let ty = body.local_decls[destination.local].ty;
                destination.projection.is_empty() && (native_float(ty)
                    || matches!(*ty.kind(), ty::Bool | ty::Uint(UintTy::U32 | UintTy::U64)))
            }
            _ => false,
        })
        && !rustc_data_structures::graph::is_cyclic(&body.basic_blocks)
}

fn bit_ty<'tcx>(tcx: TyCtxt<'tcx>, ty: Ty<'tcx>) -> Ty<'tcx> {
    if ty == tcx.types.f32 { tcx.types.u32 } else { tcx.types.u64 }
}

fn block_effects<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    body: &Body<'tcx>,
    block: BasicBlock,
    ty: Ty<'tcx>,
    expansion: &mut Expansion,
    locals: &mut [Option<ScalarValue>],
    predicates: &mut [Option<Value>],
    integers: &[Option<CPlace<'tcx>>],
    output: Option<&Output<'tcx>>,
    span: Span,
) -> Option<Call<'tcx>> {
    let tcx = fx.tcx;
    let fail = |why: &str| -> ! {
        tcx.dcx().span_fatal(span, format!("unsupported Rustle autodiff: {why}"))
    };
    let mixed = output.is_some() && integers.is_empty() && mixed_float_body(body);
    let fields = if expansion.active.len() == 1 && !expansion.ref_fields.is_empty() { expansion.ref_fields.as_slice() } else { &[] };
    let output_store = |place: &Place<'tcx>| {
        expansion.active.len() == 1 && expansion.destination == Some(place.local)
            && place.projection.len() == 1 && matches!(place.projection[0], PlaceElem::Deref)
    };
    let predicate = |fx: &mut FunctionCx<'_, '_, 'tcx>,
                     predicates: &[Option<Value>], locals: &[Option<ScalarValue>], x: &Operand<'tcx>| {
        if x.ty(body, tcx) != tcx.types.bool {
            fail("expected a boolean operand");
        }
        if x.constant().is_some() {
            return codegen_operand(fx, x).load_scalar(fx);
        }
        let Some(p) = x.place() else { fail("expected a comparison result") };
        if !p.projection.is_empty() {
            if let Some(record) = fields.get(p.local.index())
                && let Some(keys) = &record.keys
                && let Some(key) = record_field(fx, body, p, tcx.types.bool)
            {
                if dynamic_path(&key) {
                    let (addr, _) = array_field_addresses(fx, record, &key, p, locals)
                        .unwrap_or_else(|| fail("expected an indexed boolean field"));
                    return CPlace::for_ptr(Pointer::new(addr), fx.layout_of(tcx.types.bool))
                        .to_cvalue(fx).load_scalar(fx);
                }
                if let Some(index) = keys.iter().position(|k| k == &key) {
                    return record.values[index].0;
                }
            }
            if let Some(record) = fields.get(p.local.index())
                && let Some(selected) = slice_record_places(fx, body, p, locals, tcx.types.bool, &record.slices)
            {
                return selected[0].to_cvalue(fx).load_scalar(fx);
            }
            fail("expected a boolean local");
        }
        predicates[p.local.index()].unwrap_or_else(|| fail("expected a comparison result"))
    };
    let statements = &body.basic_blocks[block].statements;
    for (position, stmt) in statements.iter().enumerate() {
        let assign = match &stmt.kind {
            StatementKind::StorageLive(_)
            | StatementKind::StorageDead(_)
            | StatementKind::ConstEvalCounter
            | StatementKind::Nop
            | StatementKind::FakeRead(..)
            | StatementKind::PlaceMention(..)
            | StatementKind::BackwardIncompatibleDropHint { .. }
            | StatementKind::AscribeUserType(..) => continue,
            StatementKind::Assign(assign) => assign,
            _ => fail("unsupported primal statement"),
        };
        let (dst, rhs) = &**assign;
        if !dst.projection.is_empty() && !output_store(dst) {
            fail("expected an unprojected local");
        }
        // Both predicates and quantized floats produce discrete values.
        // Keep the cast's primal semantics but detach the derivative edge.
        if let Rvalue::Cast(kind, x, to) = rhs
            && counters::integer(*to)
            && let Some(value) = (match kind {
                CastKind::IntToInt if x.ty(body, tcx) == tcx.types.bool => {
                    let flag = predicate(fx, predicates, locals, x);
                    Some(counters::cast(fx, flag, tcx.types.bool, *to))
                }
                CastKind::FloatToInt if x.ty(body, tcx) == ty || (mixed && native_float(x.ty(body, tcx))) => {
                    let from = x.ty(body, tcx);
                    let src = read(fx, body, locals, fields, &mut expansion.graph, x, from)
                        .unwrap_or_else(|| fail("expected a float operand")).0;
                    let dst = fx.clif_type(*to).unwrap();
                    Some(crate::cast::clif_int_or_float_cast(fx, src, false, dst, matches!(to.kind(), ty::Int(_))))
                }
                _ => None,
            })
        {
            if integers.is_empty() {
                locals[dst.local.index()] = Some(ScalarValue(value, None));
            } else {
                let slot = integers[dst.local.index()].unwrap_or_else(|| fail("expected integer destination"));
                slot.write_cvalue(fx, CValue::by_val(value, slot.layout()));
            }
            continue;
        }
        if !integers.is_empty() && counters::assign(
            fx, body, integers, predicates, dst.local, rhs, span,
        ) {
            continue;
        }
        // The sole writable reference is represented by its current scalar
        // value in locals. A write replaces the previous graph edge.
        let dst_ty = if output_store(dst) { ty } else { body.local_decls[dst.local].ty };
        if integers.is_empty() && dst.local.index() > body.arg_count
            && let Some(category) = category_ref(tcx, dst_ty)
        {
            let tag = match rhs {
                Rvalue::Ref(_, _, place) if place.projection.is_empty()
                    && place.local.index() > body.arg_count
                    && body.local_decls[place.local].ty == category =>
                    locals[place.local.index()].map(|v| v.0),
                Rvalue::Use(op, _) => category_operand(fx, body, locals, op),
                _ => None,
            }.unwrap_or_else(|| fail("unsupported FpCategory borrow"));
            locals[dst.local.index()] = Some(ScalarValue(tag, None));
            continue;
        }
        if matches!(dst_ty.kind(), ty::FnPtr(..)) && static_item(fx, body, dst.local).is_some() {
            // The call consumes the item directly, without loading a runtime address.
            continue;
        }
        if shared_scalar(dst_ty, ty) && let Rvalue::Use(op, _) = rhs
            && let Some(p) = op.place() && let Some(record) = fields.get(p.local.index())
            && let Some(keys) = &record.keys && let Some(key) = record_field(fx, body, p, ty)
            && key.last() == Some(&RecordStep::SharedScalar)
        {
            let i = keys.iter().position(|k| k == &key)
                .unwrap_or_else(|| fail("missing shared scalar projection"));
            locals[dst.local.index()] = Some(record.values[i]);
            continue;
        }
        if !fields.is_empty() {
            let source = match rhs {
                Rvalue::Use(op, _) => box_load(body, op, ty),
                Rvalue::Cast(CastKind::BoxDerefTransmute, ..) => box_pointer(body, dst.local, ty),
                _ => None,
            };
            if let Some(source) = source && fields[source.index()].raw_shadow.is_some() {
                locals[dst.local.index()] = locals[source.index()];
                continue;
            }
        }
        // rustc emits pointer-to-unit casts and address bitcasts before
        // checked dereferences. Keep the address separate from the float.
        if let ty::RawPtr(t, _) = *dst_ty.kind()
            && t.is_unit()
            && let Rvalue::Cast(CastKind::PtrToPtr, op, _) = rhs
            && let Some(src) = op.place().and_then(|p| p.as_local())
            && (fields.get(src.index()).is_some_and(|f| f.raw_shadow.is_some())
                || (!fields.is_empty() && box_pointer(body, src, ty).is_some()))
        {
            locals[dst.local.index()] = locals[src.index()];
            continue;
        }
        // Loop expressions can leave explicit, effect-free unit values.
        if dst_ty.is_unit() && matches!(rhs, Rvalue::Use(_, _) | Rvalue::Aggregate(_, _)) {
            continue;
        }
        // Loop counters live in CPlaces. Acyclic integer operands live in
        // the current branch's scalar frame, with no derivative node.
        if (dst_ty == ty || (mixed && native_float(dst_ty)))
            && let Rvalue::Cast(mir::CastKind::IntToFloat, x, _) = rhs
        {
            let src = x.ty(body, tcx);
            if !counters::integer(src) {
                fail("unsupported integer cast");
            }
            let value = if integers.is_empty() {
                read(fx, body, locals, fields, &mut expansion.graph, x, src)
                    .unwrap_or_else(|| fail("expected an integer operand")).0
            } else {
                counters::operand(fx, integers, x).unwrap_or_else(|| fail("expected a counter")).load_scalar(fx)
            };
            let to = fx.clif_type(dst_ty).unwrap();
            let float = crate::cast::clif_int_or_float_cast(fx, value, matches!(src.kind(), ty::Int(_)), to, false);
            locals[dst.local.index()] = Some(ScalarValue(float, None));
            continue;
        }
        if integers.is_empty()
            && let Rvalue::BinaryOp(op, pair) = rhs
            && let Some(wrapping @ (BinOp::Add | BinOp::Sub | BinOp::Mul)) = op.overflowing_to_wrapping()
            && counters::integer(pair.0.ty(body, tcx))
        {
            let int_ty = pair.0.ty(body, tcx);
            let layout = fx.layout_of(int_ty);
            let mut load = |x: &Operand<'tcx>| {
                let value = read(fx, body, locals, fields, &mut expansion.graph, x, int_ty)
                    .unwrap_or_else(|| fail("expected checked integer operands"));
                CValue::by_val(value.0, layout)
            };
            let a = load(&pair.0);
            let b = load(&pair.1);
            let checked = crate::num::codegen_checked_int_binop(fx, wrapping, a, b);
            let (value, overflow) = checked.load_scalar_pair(fx);
            locals[dst.local.index()] = Some(ScalarValue(value, None));
            predicates[dst.local.index()] = Some(overflow);
            continue;
        }
        // Partially inlined classify can retain enum constants in
        // individual arms before the shared discriminant read.
        if integers.is_empty() && dst.local.index() > body.arg_count
            && let Rvalue::Use(op, _) = rhs
            && let Some(c) = op.constant()
            && let Some(tags) = category_tags(tcx, dst_ty)
        {
            let tag = crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int()
                .map(|value| value.to_uint(value.size()))
                .filter(|value| tags.contains(value))
                .unwrap_or_else(|| fail("unsupported FpCategory constant"));
            let raw = fx.bcx.ins().iconst(fx.pointer_type, tag as i64);
            locals[dst.local.index()] = Some(ScalarValue(raw, None));
            continue;
        }
        if integers.is_empty() && dst_ty == tcx.types.isize
            && let Rvalue::Discriminant(p) = rhs
            && p.projection.is_empty() && p.local.index() > body.arg_count
            && category_tags(tcx, body.local_decls[p.local].ty).is_some()
        {
            locals[dst.local.index()] = locals[p.local.index()];
            continue;
        }
        if integers.is_empty() && counters::integer(dst_ty) {
            let mut load = |x: &Operand<'tcx>| {
                let src = x.ty(body, tcx);
                if !counters::integer(src) { fail("expected an integer operand"); }
                read(fx, body, locals, fields, &mut expansion.graph, x, src)
                    .unwrap_or_else(|| fail("expected an integer operand")).0
            };
            let value = match rhs {
                Rvalue::Cast(CastKind::Transmute, x, _) if dst_ty == tcx.types.usize
                    && matches!(*x.ty(body, tcx).kind(), ty::RawPtr(t, _) if t.is_unit()) => {
                    x.place().and_then(|p| p.as_local()).and_then(|l| locals[l.index()])
                        .unwrap_or_else(|| fail("expected a pointer address")).0
                }
                Rvalue::UnaryOp(mir::UnOp::PtrMetadata, x) if dst_ty == tcx.types.usize => {
                    let ptr = x.place().filter(|p| p.projection.is_empty())
                        .and_then(|p| fields.get(p.local.index())).and_then(|f| f.slices.first())
                        .unwrap_or_else(|| fail("expected a slice input"));
                    ptr.1
                }
                Rvalue::Cast(mir::CastKind::Transmute, x, _)
                    if (x.ty(body, tcx) == ty || (mixed && native_float(x.ty(body, tcx))))
                        && dst_ty == bit_ty(tcx, x.ty(body, tcx)) =>
                {
                    let ty = x.ty(body, tcx);
                    let float = read(fx, body, locals, fields, &mut expansion.graph, x, ty)
                        .unwrap_or_else(|| fail("expected a scalar bitcast")).0;
                    codegen_bitcast(fx, if ty == tcx.types.f32 { types::I32 } else { types::I64 }, float)
                }
                Rvalue::Use(x, _) => load(x),
                Rvalue::Cast(CastKind::IntToInt, x, _) => {
                    let value = load(x);
                    counters::cast(fx, value, x.ty(body, tcx), dst_ty)
                }
                Rvalue::UnaryOp(UnOp::Neg, x) => {
                    let value = load(x);
                    fx.bcx.ins().ineg(value)
                }
                Rvalue::UnaryOp(UnOp::Not, x) => {
                    let value = load(x);
                    fx.bcx.ins().bnot(value)
                }
                Rvalue::BinaryOp(op @ (BinOp::Add | BinOp::Sub | BinOp::Mul
                    | BinOp::BitAnd | BinOp::BitOr | BinOp::BitXor
                    | BinOp::Shl | BinOp::Shr | BinOp::ShlUnchecked | BinOp::ShrUnchecked
                    | BinOp::Div | BinOp::Rem
                    | BinOp::AddUnchecked | BinOp::SubUnchecked | BinOp::MulUnchecked), pair) => {
                    let a = load(&pair.0);
                    let b = load(&pair.1);
                    // A shift count can have a different width and signedness.
                    let lhs = CValue::by_val(a, fx.layout_of(dst_ty));
                    let rhs = CValue::by_val(b, fx.layout_of(pair.1.ty(body, tcx)));
                    crate::num::codegen_binop(fx, *op, lhs, rhs)
                        .load_scalar(fx)
                }
                _ => fail("unsupported integer operation"),
            };
            locals[dst.local.index()] = Some(ScalarValue(value, None));
            continue;
        }
        if dst_ty == tcx.types.bool {
            let value = match rhs {
                Rvalue::Use(x, _) => predicate(fx, predicates, locals, x),
                Rvalue::UnaryOp(UnOp::Not, x) => {
                    let value = predicate(fx, predicates, locals, x);
                    fx.bcx.ins().icmp_imm_u(IntCC::Equal, value, 0)
                }
                // Rust booleans have canonical 0/1 values and false < true.
                // They control the active path without adding tangent edges.
                Rvalue::BinaryOp(op, pair) if pair.0.ty(body, tcx) == tcx.types.bool => {
                    let a = predicate(fx, predicates, locals, &pair.0);
                    let b = predicate(fx, predicates, locals, &pair.1);
                    match op {
                        BinOp::BitAnd => fx.bcx.ins().band(a, b),
                        BinOp::BitOr => fx.bcx.ins().bor(a, b),
                        BinOp::BitXor => fx.bcx.ins().bxor(a, b),
                        BinOp::Eq => fx.bcx.ins().icmp(IntCC::Equal, a, b),
                        BinOp::Ne => fx.bcx.ins().icmp(IntCC::NotEqual, a, b),
                        BinOp::Lt => fx.bcx.ins().icmp(IntCC::UnsignedLessThan, a, b),
                        BinOp::Le => fx.bcx.ins().icmp(IntCC::UnsignedLessThanOrEqual, a, b),
                        BinOp::Gt => fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, a, b),
                        BinOp::Ge => fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, a, b),
                        _ => fail("unsupported boolean operation"),
                    }
                }
                Rvalue::BinaryOp(op, pair) if integers.is_empty() && counters::integer(pair.0.ty(body, tcx)) => {
                    let int_ty = pair.0.ty(body, tcx);
                    let layout = fx.layout_of(int_ty);
                    let mut load = |x: &Operand<'tcx>| {
                        let value = read(fx, body, locals, fields, &mut expansion.graph, x, int_ty)
                            .unwrap_or_else(|| fail("expected integer comparison operands"));
                        CValue::by_val(value.0, layout)
                    };
                    let a = load(&pair.0);
                    let b = load(&pair.1);
                    crate::num::codegen_binop(fx, *op, a, b).load_scalar(fx)
                }
                Rvalue::BinaryOp(op, operands) => {
                    let cc = match op {
                        BinOp::Eq => FloatCC::Equal,
                        BinOp::Ne => FloatCC::NotEqual,
                        BinOp::Lt => FloatCC::LessThan,
                        BinOp::Le => FloatCC::LessThanOrEqual,
                        BinOp::Gt => FloatCC::GreaterThan,
                        BinOp::Ge => FloatCC::GreaterThanOrEqual,
                        _ => fail("expected a float comparison"),
                    };
                    let comparison_ty = if mixed { operands.0.ty(body, tcx) } else { ty };
                    let mut load = |x: &Operand<'tcx>| read(fx, body, locals, fields, &mut expansion.graph, x, comparison_ty)
                        .unwrap_or_else(|| fail("expected float comparison operands")).0;
                    let a = load(&operands.0);
                    let b = load(&operands.1);
                    fx.bcx.ins().fcmp(cc, a, b)
                }
                _ => fail("unsupported boolean operation"),
            };
            predicates[dst.local.index()] = Some(value);
            continue;
        }
        let ty = if mixed { dst_ty } else { ty };
        if dst_ty != ty {
            fail("expected a scalar float local");
        }
        let mut load = |op: &Operand<'tcx>| read(fx, body, locals, fields, &mut expansion.graph, op, ty)
            .unwrap_or_else(|| fail("unsupported primal operand"));
        let value = match rhs {
            Rvalue::Use(x, _) => load(x),
            Rvalue::Cast(CastKind::FloatToFloat, op, _) if mixed => {
                let from = op.ty(body, tcx);
                if !matches!(*from.kind(), ty::Float(FloatTy::F32 | FloatTy::F64)) {
                    fail("expected f32 or f64 cast operand");
                }
                let x = read(fx, body, locals, fields, &mut expansion.graph, op, from)
                    .unwrap_or_else(|| fail("unsupported cast operand"));
                if from == ty {
                    x
                } else {
                    expansion.graph.record(convert_float(fx, x.0), x.edge(Weight::FloatCast), None, None)
                }
            }
            Rvalue::UnaryOp(UnOp::Neg, x) => {
                let x = load(x);
                expansion.graph.record(negate_float(fx, x.0), x.edge(Weight::Neg), None, None)
            }
            Rvalue::BinaryOp(op, operands) => {
                let a = load(&operands.0);
                let b = load(&operands.1);
                if matches!(op, BinOp::Mul | BinOp::Add) && let Some(result) = midpoint_sum(
                    fx, body, stmt.source_info.scope, &statements[..position], &mut expansion.graph,
                    expansion.active.last().copied(), ty, *op, operands, a, b,
                ) {
                    result
                } else if *op == BinOp::Mul && let Some(result) = atanh_scale(
                    fx, body, stmt.source_info.scope, &mut expansion.graph, expansion.active.last().copied(),
                    ty, &operands.0, a.0, b,
                ) {
                    result
                } else if *op == BinOp::Div && let Some(weight) = reciprocal_weight(fx, &operands.0, ty, b.0) {
                    let primal = arithmetic(fx, *op, a.0, b.0);
                    expansion.graph.record(primal, b.edge(weight), None, None)
                } else {
                    binary(fx, &mut expansion.graph, *op, a, b).unwrap_or_else(|| fail("unsupported arithmetic operation"))
                }
            }
            _ => fail("unsupported primal expression"),
        };
        locals[dst.local.index()] = Some(value);
    }
    if let TerminatorKind::Call { func, args, destination, target: Some(next), .. } =
        &body.basic_blocks[block].terminator().kind
    {
        // A mixed-width caller can cast before or after a scalar call.
        // Use the call's destination width to check all its arguments.
        let ty = if mixed {
            let result = body.local_decls[destination.local].ty;
            if native_float(result) {
                result
            } else {
                // Predicates and to_bits have no float result. Recover
                // the width from their receiver, then verify the ABI.
                let input = args.first().map(|a| a.node.ty(body, tcx))
                    .filter(|t| native_float(*t))
                    .unwrap_or_else(|| fail("expected a float predicate argument"));
                if result != tcx.types.bool && result != bit_ty(tcx, input) {
                    fail("expected a matching predicate or bit pattern");
                }
                input
            }
        } else { ty };
        // A scalar helper can panic before producing its result. Make
        // earlier writes visible first, even if it is called in a loop.
        if let Some((place, value)) = pending_store(expansion, locals, output) {
            place.write_cvalue(fx, CValue::by_val(value, place.layout()));
        }
        // Before inlining, std's sin_cos returns a pair projected by the
        // following block. Save the original scalar and derivative node in
        // this local's frame. Reading a field then emits the same operation
        // as the inlined MIR. No arbitrary tuple constructor is accepted.
        if integers.is_empty() && destination.projection.is_empty()
            && destination.local.index() > body.arg_count
            && trig_pair_type(body.local_decls[destination.local].ty, ty)
            && let [arg] = &args[..]
            && let Some((method, _)) = func.const_fn_def()
            && !method.is_local()
            && tcx.lang_items().start_fn().is_some_and(|start| start.krate == method.krate)
            && tcx.crate_name(method.krate).as_str() == "std"
            && tcx.opt_item_name(method).is_some_and(|n| n.as_str() == "sin_cos")
            && tcx.inherent_impl_of_assoc(method).is_some()
            && let Some(owner) = tcx.impl_of_assoc(method)
            && tcx.type_of(owner).instantiate_identity().skip_norm_wip() == ty
        {
            let x = read(fx, body, locals, fields, &mut expansion.graph, &arg.node, ty)
                .unwrap_or_else(|| fail("unsupported sin_cos input"));
            locals[destination.local.index()] = Some(x);
            return None;
        }
        if integers.is_empty() && destination.projection.is_empty()
            && destination.local.index() > body.arg_count
            && let Some(tags) = category_tags(tcx, body.local_decls[destination.local].ty)
            && let [arg] = &args[..]
            && let Some((method, _)) = func.const_fn_def()
            && core_float_method(tcx, method, ty).is_some_and(|name| name.as_str() == "classify")
        {
            let x = read(fx, body, locals, fields, &mut expansion.graph, &arg.node, ty)
                .unwrap_or_else(|| fail("unsupported classify input"));
            let tag = classify_float(fx, x.0, tags);
            locals[destination.local.index()] = Some(ScalarValue(tag, None));
            return None;
        }
        if !output_store(destination)
            && (!destination.projection.is_empty()
                || (body.local_decls[destination.local].ty != ty
                    && body.local_decls[destination.local].ty != tcx.types.bool
                    && !(integers.is_empty() && body.local_decls[destination.local].ty == bit_ty(tcx, ty))))
        {
            fail("expected a scalar call result");
        }
        let item = if func.const_fn_def().is_some() {
            func.ty(body, tcx)
        } else if let Some(known) = constant_item(fx, body, func) {
            known
        } else {
            func.place().and_then(|p| p.as_local()).and_then(|l| static_item(fx, body, l))
                .unwrap_or_else(|| fail("expected a direct function call"))
        };
        let ty::FnDef(callee, _) = *item.kind() else { fail("expected a function item") };
        if integers.is_empty() && body.local_decls[destination.local].ty == tcx.types.bool
            && let [a, b] = &args[..]
            && let Some(trait_id) = tcx.trait_of_assoc(callee)
            && Some(trait_id) == tcx.lang_items().eq_trait()
            && let Some(name) = tcx.opt_item_name(callee)
            && matches!(name.as_str(), "eq" | "ne")
            && let Some(left) = category_operand(fx, body, locals, &a.node)
            && let Some(right) = category_operand(fx, body, locals, &b.node)
        {
            let cc = if name.as_str() == "eq" { IntCC::Equal } else { IntCC::NotEqual };
            predicates[destination.local.index()] = Some(fx.bcx.ins().icmp(cc, left, right));
            return None;
        }
        if body.local_decls[destination.local].ty == tcx.types.bool
            && let [arg] = &args[..]
            && let Some(name) = core_float_method(tcx, callee, ty)
            && matches!(name.as_str(), "is_normal" | "is_subnormal")
        {
            let x = read(fx, body, locals, fields, &mut expansion.graph, &arg.node, ty)
                .unwrap_or_else(|| fail("unsupported classification input"));
            predicates[destination.local.index()] = Some(normality(fx, x.0, name.as_str() == "is_normal"));
            return None;
        }
        // Before inlining, From and Into carry the primitive conversion
        // through a trait call. Restrict this path to the compiler's own
        // trait identities and primitive scalar inputs and outputs.
        if let [arg] = &args[..]
            && let Some(trait_id) = tcx.trait_of_assoc(callee)
            && (tcx.is_diagnostic_item(rustc_span::sym::From, trait_id)
                || tcx.is_diagnostic_item(rustc_span::sym::Into, trait_id))
            && native_float(ty) && destination.ty(body, tcx).ty == ty
        {
            let from = arg.node.ty(body, tcx);
            let value = if from == ty || (mixed && from == tcx.types.f32 && ty == tcx.types.f64) {
                let x = read(fx, body, locals, fields, &mut expansion.graph, &arg.node, from)
                    .unwrap_or_else(|| fail("expected a primitive float conversion"));
                if from == ty { x } else {
                    expansion.graph.record(convert_float(fx, x.0), x.edge(Weight::FloatCast), None, None)
                }
            } else if counters::integer(from) || from == tcx.types.bool {
                let input = if from == tcx.types.bool {
                    predicate(fx, predicates, locals, &arg.node)
                } else if integers.is_empty() {
                    read(fx, body, locals, fields, &mut expansion.graph, &arg.node, from)
                        .unwrap_or_else(|| fail("expected an integer conversion")).0
                } else {
                    counters::operand(fx, integers, &arg.node)
                        .unwrap_or_else(|| fail("expected a counter conversion")).load_scalar(fx)
                };
                let to = fx.clif_type(ty).unwrap();
                let signed = matches!(from.kind(), ty::Int(_));
                let converted = crate::cast::clif_int_or_float_cast(fx, input, signed, to, false);
                ScalarValue(converted, None)
            } else {
                fail("unsupported primitive conversion")
            };
            locals[destination.local.index()] = Some(value);
            return None;
        }
        let mut exponent = false;
        let values: Vec<_> = args.iter().enumerate().map(|(i, arg)| {
            let arg_ty = arg.node.ty(body, tcx);
            if arg_ty == tcx.types.bool && tcx.intrinsic(callee).is_none() {
                return ScalarValue(predicate(fx, predicates, locals, &arg.node), None);
            }
            if counters::integer(arg_ty) {
                if tcx.intrinsic(callee).is_some() {
                    if arg_ty != tcx.types.i32 || i != 1 || args.len() != 2 {
                        fail("unsupported intrinsic argument");
                    }
                    exponent = true;
                }
                if !integers.is_empty() {
                    let n = counters::operand(fx, integers, &arg.node)
                        .unwrap_or_else(|| fail("unsupported integer exponent"));
                    return ScalarValue(n.load_scalar(fx), None);
                }
            } else if shared_scalar(arg_ty, ty) {
                // Shared inputs already hold the loaded float and its derivative node.
                let Some(p) = arg.node.place() else { fail("expected a shared scalar input") };
                if !p.projection.is_empty() {
                    fail("expected a shared scalar input");
                }
            } else if arg_ty != ty && !(mixed && native_float(arg_ty)
                && tcx.intrinsic(callee).is_none() && tcx.trait_of_assoc(callee).is_none())
            {
                fail("unsupported call argument");
            }
            read(fx, body, locals, fields, &mut expansion.graph, &arg.node, arg_ty).unwrap_or_else(|| fail("unsupported call argument"))
        }).collect();
        let result = if tcx.intrinsic(callee).is_some() {
            let name = tcx.item_name(callee);
            if exponent {
                if !matches!(name.as_str(), "powi" | "powif32" | "powif64") {
                    fail("expected an integer power intrinsic");
                }
                power(fx, &mut expansion.graph, values[0], values[1].0, ty == tcx.types.f32)
            } else {
                math(fx, &mut expansion.graph, name.as_str(), ty == tcx.types.f32, &values)
                    .unwrap_or_else(|| fail("unsupported math intrinsic"))
            }
        } else if args.len() == 3
            && args.iter().all(|arg| arg.node.ty(body, tcx) == ty)
            && destination.ty(body, tcx).ty == ty
            && let Some(clamped) = float_clamp(fx, &mut expansion.graph, item, ty, &values, span)
        {
            clamped
        } else if matches!(args.len(), 1 | 2)
            && args.iter().all(|arg| arg.node.ty(body, tcx) == ty)
            && destination.ty(body, tcx).ty == ty
            && let Some(name) = standard_math(tcx, callee, ty == tcx.types.f32)
        {
            math(fx, &mut expansion.graph, name, ty == tcx.types.f32, &values)
                .unwrap_or_else(|| fail("unsupported standard math function"))
        } else if let Some(trait_id) = tcx.trait_of_assoc(callee)
            && args.iter().all(|arg| {
                let t = arg.node.ty(body, tcx);
                t == ty || shared_scalar(t, ty)
            })
        {
            // Before MIR inlining, operations on &f32 and &f64 call core's
            // forwarding impls. Match the language traits, never method names.
            let lang = tcx.lang_items();
            if let [x] = values.as_slice() && Some(trait_id) == lang.neg_trait() {
                expansion.graph.record(negate_float(fx, x.0), x.edge(Weight::Neg), None, None)
            } else {
                let [a, b] = values.as_slice() else { fail("unsupported scalar trait call") };
                let op = [
                    (lang.add_trait(), BinOp::Add), (lang.sub_trait(), BinOp::Sub),
                    (lang.mul_trait(), BinOp::Mul), (lang.div_trait(), BinOp::Div),
                    (lang.rem_trait(), BinOp::Rem),
                ].into_iter().find_map(|(id, op)| (id == Some(trait_id)).then_some(op))
                    .unwrap_or_else(|| fail("unsupported scalar trait call"));
                binary(fx, &mut expansion.graph, op, *a, *b)
                    .unwrap_or_else(|| fail("unsupported arithmetic operation"))
            }
        } else {
            use rustc_hir::def::DefKind;
            if !matches!(tcx.def_kind(callee), DefKind::Fn | DefKind::AssocFn)
                || !tcx.is_mir_available(callee)
            {
                fail("expected a direct callee with available MIR");
            }
            let mir = tcx.optimized_mir(callee);
            let caller = body;
            let body = if tcx.generics_of(callee).count() == 0 {
                mir
            } else {
                // A helper can use different type and const substitutions
                // from its caller. Accept free functions and inherent methods.
                use rustc_middle::ty::layout::HasTypingEnv as _;
                if tcx.trait_of_assoc(callee).is_some() { fail("unsupported generic trait method"); }
                let instance = resolve_item(fx, item)
                    .filter(|i| i.def_id() == callee)
                    .unwrap_or_else(|| fail("expected a concrete scalar helper"));
                let resolved = instance.try_instantiate_mir_and_normalize_erasing_regions(
                    tcx, fx.typing_env(), ty::EarlyBinder::bind(tcx, mir.clone()),
                ).unwrap_or_else(|_| fail("could not specialize scalar helper"));
                tcx.arena.alloc(resolved)
            };
            // Check the specialized MIR rather than assuming a helper
            // converts its arguments to the result type on entry.
            if mixed && args.iter().any(|arg| {
                let input = arg.node.ty(caller, tcx);
                native_float(input) && input != ty
            }) && (!mixed_float_body(body)
                || body.local_decls[mir::RETURN_PLACE].ty != ty
                || body.args_iter().zip(args.iter()).any(|(local, arg)| {
                    body.local_decls[local].ty != arg.node.ty(caller, tcx)
                }))
            {
                fail("expected a matching mixed scalar helper");
            }
            return Some(Call {
                callee_ty: ty, callee, body,
                arguments: values,
                destination: destination.local,
                resume: *next,
            });
        };
        locals[destination.local.index()] = Some(result);
    }
    None
}

// A loop block has one local derivative graph. Merge a helper's two
// scalar return arms there only when both are safe to evaluate eagerly.
// No loads through references, calls, integer traps or side effects.
fn loop_selection<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, body: &Body<'tcx>, ty: Ty<'tcx>,
    expansion: &mut Expansion, locals: &[Option<ScalarValue>], predicates: &[Option<Value>],
    discr: &Operand<'tcx>, yes: BasicBlock, no: BasicBlock, span: Span,
) -> Option<(BasicBlock, ScalarValue)> {
    let tcx = fx.tcx;
    if discr.ty(body, tcx) != tcx.types.bool || body.local_decls[mir::RETURN_PLACE].ty != ty {
        return None;
    }
    let flag = predicates[discr.place()?.as_local()?.index()]?;
    let pure = |op: &Operand<'tcx>| op.ty(body, tcx) == ty
        && op.place().is_none_or(|p| p.projection.is_empty());
    let mut arm = |bb: BasicBlock| {
        let data = &body.basic_blocks[bb];
        let TerminatorKind::Goto { target, .. } = &data.terminator().kind else { return None };
        let end = &body.basic_blocks[*target];
        let inert = |s: &mir::Statement<'tcx>| matches!(&s.kind,
            StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop);
        if !matches!(end.terminator().kind, TerminatorKind::Return)
            || !end.statements.iter().all(inert)
        {
            return None;
        }
        let mut result = None;
        for stmt in &data.statements {
            if inert(stmt) { continue; }
            let StatementKind::Assign(a) = &stmt.kind else { return None };
            let dest = a.0.as_local()?;
            if body.local_decls[dest].ty != ty { return None; }
            match &a.1 {
                Rvalue::Use(op, _) | Rvalue::UnaryOp(UnOp::Neg, op) if pure(op) => {}
                Rvalue::BinaryOp(BinOp::Add | BinOp::Sub | BinOp::Mul, pair)
                    if pure(&pair.0) && pure(&pair.1) => {}
                _ => return None,
            }
            if dest == mir::RETURN_PLACE { result = Some(dest); }
        }
        let result = result?;
        let mut values = locals.to_vec();
        if block_effects(fx, body, bb, ty, expansion, &mut values, &mut predicates.to_vec(),
                         &[], None, span).is_some() { return None; }
        Some((*target, values[result.index()]?))
    };
    let (target, left) = arm(yes)?;
    let (other, right) = arm(no)?;
    if target != other { return None; }
    let value = fx.bcx.ins().select(flag, left.0, right.0);
    let inverse = fx.bcx.ins().icmp_imm_u(IntCC::Equal, flag, 0);
    let zero = if ty == tcx.types.f32 { fx.bcx.ins().f32const(0.) } else { fx.bcx.ins().f64const(0.) };
    let result = expansion.graph.record(value, left.edge(Weight::Selected { enabled: flag, zero }),
        right.edge(Weight::Selected { enabled: inverse, zero }), None);
    Some((target, result))
}

fn enter<'tcx>(
    tcx: TyCtxt<'tcx>,
    def: DefId,
    ty: Ty<'tcx>,
    arity: usize,
    expansion: &mut Expansion,
    span: Span,
    root: bool,
    body: &Body<'tcx>,
) {
    let fail = |why: &str| -> ! {
        tcx.dcx().span_fatal(span, format!("unsupported Rustle autodiff: {why}"))
    };
    if expansion.active.contains(&def) {
        fail("recursive calls");
    }
    if expansion.active.len() >= 32 || expansion.remaining == 0 {
        fail("scalar call expansion limit exceeded");
    }
    expansion.active.push(def);
    expansion.remaining -= 1;
    let stored = root && expansion.destination.is_some();
    let mixed = mixed_float_body(body) && (root || body.args_iter().all(|arg| {
        let input = body.local_decls[arg].ty;
        native_float(input) || input == tcx.types.bool || counters::integer(input)
    }));
    let result_ty = body.local_decls[mir::RETURN_PLACE].ty;
    if (!stored && result_ty != ty && (root || (result_ty != tcx.types.bool && result_ty != bit_ty(tcx, ty))))
        || body.arg_count != arity
        || body.args_iter().any(|arg| {
            let arg_ty = body.local_decls[arg].ty;
            !mixed && arg_ty != ty && arg_ty != tcx.types.bool && !counters::integer(arg_ty)
                && !shared_scalar(arg_ty, ty) && !(root && (value_record(arg_ty)
                    || reference_input(tcx, arg_ty, ty)
                    // Root activities and array lengths were checked
                    // before entry. These shared inputs are Const only.
                    || matches!(*arg_ty.kind(), ty::Ref(_, target, m) if !m.is_mut()
                        && matches!(*target.kind(), ty::Slice(e) | ty::Array(e, _)
                            if counters::integer(e) || e == tcx.types.bool))))
        })
    {
        fail("expected a matching scalar callee signature");
    }
    if !root && rustc_data_structures::graph::is_cyclic(&body.basic_blocks) {
        fail("cyclic control flow in a non-inlined callee");
    }
}

fn evaluate<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    def: DefId,
    ty: Ty<'tcx>,
    inputs: Vec<ScalarValue>,
    expansion: &mut Expansion,
    span: Span,
    output: Option<&Output<'tcx>>,
    mut body: &Body<'tcx>,
) -> Option<ScalarValue> {
    let tcx = fx.tcx;
    let fail = |why: &str| -> ! {
        tcx.dcx().span_fatal(span, format!("unsupported Rustle autodiff: {why}"))
    };
    enter(tcx, def, ty, inputs.len(), expansion, span, output.is_some(), body);
    if rustc_data_structures::graph::is_cyclic(&body.basic_blocks) {
        let Some(out) = output else {
            fail("cyclic control flow in a non-inlined callee");
        };
        loops::lower(fx, body, ty, inputs, expansion, out, None, span);
        expansion.active.pop();
        return None;
    }
    // Boolean controls have no derivative nodes. Preserve them separately
    // across call boundaries and restore them with the caller's predicates.
    let frame = |body: &Body<'tcx>, inputs: Vec<ScalarValue>| {
        let mut locals = vec![None; body.local_decls.len()];
        let mut predicates = vec![None; body.local_decls.len()];
        for (arg, input) in body.args_iter().zip(inputs) {
            if body.local_decls[arg].ty == tcx.types.bool {
                predicates[arg.index()] = Some(input.0);
            } else {
                locals[arg.index()] = Some(input);
            }
        }
        (locals, predicates)
    };
    let (mut locals, mut predicates) = frame(body, inputs);
    let mut block = mir::START_BLOCK;
    if output.is_some() && !expansion.ref_fields.is_empty()
        && let Some((buffer, next)) = array_copy(fx, body, ty)
    {
        let fields = &mut expansion.ref_fields;
        fields.resize_with(buffer.index() + 1, RefFields::default);
        fields[buffer.index()].values = fields[1].values.clone();
        block = next;
    }
    let mut pending: Vec<Pending<'_, 'tcx>> = Vec::new();
    let mut callers: Vec<Caller<'_, 'tcx>> = Vec::new();
    let mut exit: Option<Block> = None;
    let mut splits = 0;
    loop {
        let term = &body.basic_blocks[block].terminator().kind;
        let frame_ty = callers.last().map_or(ty, |caller| caller.callee_ty);
        if let Some(call) = block_effects(
            fx, body, block, frame_ty, expansion, &mut locals, &mut predicates, &[], output, span,
        ) {
            // A straight-line scalar wrapper can pass the graph for its
            // arguments into the loop and resume in the loop's return block.
            let resume = &body.basic_blocks[call.resume];
            if let Some(out) = output
                && expansion.active.len() == 1 && expansion.ref_fields.is_empty()
                && callers.is_empty() && pending.is_empty() && exit.is_none()
                && !mixed_float_body(body)
                && body.local_decls[call.destination].ty == ty
                && matches!(resume.terminator().kind, TerminatorKind::Return)
                && call.body.local_decls[mir::RETURN_PLACE].ty == ty
                && call.body.args_iter().all(|arg| {
                    let t = call.body.local_decls[arg].ty;
                    t == ty || t == tcx.types.bool || counters::integer(t)
                })
                && rustc_data_structures::graph::is_cyclic(&call.body.basic_blocks)
            {
                let direct = call.destination == mir::RETURN_PLACE
                    && resume.statements.iter().all(|s| matches!(&s.kind,
                        StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop));
                let caller = (!direct).then_some(Caller {
                    callee_ty: call.callee_ty, body, resume: call.resume, destination: call.destination, locals, predicates,
                });
                enter(tcx, call.callee, ty, call.arguments.len(), expansion, span, true, call.body);
                loops::lower(fx, call.body, ty, call.arguments, expansion, out, caller, span);
                expansion.active.pop();
                expansion.active.pop();
                return None;
            }
            callers.push(Caller {
                callee_ty: call.callee_ty,
                body,
                resume: call.resume,
                destination: call.destination,
                locals,
                predicates,
            });
            body = call.body;
            enter(tcx, call.callee, call.callee_ty, call.arguments.len(), expansion, span, false, body);
            (locals, predicates) = frame(body, call.arguments);
            block = mir::START_BLOCK;
            continue;
        }
        match term {
            TerminatorKind::Return => {
                let result_place = if callers.is_empty() && body.local_decls[mir::RETURN_PLACE].ty.is_unit() {
                    expansion.destination.unwrap_or(mir::RETURN_PLACE)
                } else {
                    mir::RETURN_PLACE
                };
                // Predicate helpers control the caller's branch but have no
                // tangent. Evaluate their actual MIR, including user helpers.
                let result = if body.local_decls[result_place].ty == tcx.types.bool {
                    ScalarValue(predicates[result_place.index()].unwrap_or_else(|| fail("missing predicate result")), None)
                } else {
                    locals[result_place.index()].unwrap_or_else(|| fail("missing return value"))
                };
                if let Some(caller) = callers.pop() {
                    expansion.active.pop();
                    body = caller.body;
                    block = caller.resume;
                    locals = caller.locals;
                    predicates = caller.predicates;
                    if body.local_decls[caller.destination].ty == tcx.types.bool {
                        predicates[caller.destination.index()] = Some(result.0);
                    } else {
                        locals[caller.destination.index()] = Some(result);
                    }
                    continue;
                }
                let Some(output) = output else {
                    expansion.active.pop();
                    return Some(result);
                };
                let update = expansion.destination.filter(|&local| local != result_place)
                    .map(|local| locals[local.index()].unwrap_or_else(|| fail("missing mutable value")));
                emit_leaf(fx, ty, result, update, &mut expansion.graph, output);
                if let Some(done) = exit {
                    fx.bcx.ins().jump(done, &[]);
                    if let Some(path) = pending.pop() {
                        fx.bcx.switch_to_block(path.entry);
                        body = path.body;
                        expansion.active = path.active;
                        callers = path.callers;
                        block = path.block;
                        locals = path.locals;
                        predicates = path.predicates;
                        expansion.graph = path.graph;
                        continue;
                    }
                    fx.bcx.switch_to_block(done);
                }
                expansion.active.pop();
                return None;
            }
            TerminatorKind::Assert { msg, target, .. }
                if counters::integer_assertion(msg) =>
            {
                let success = fx.bcx.create_block();
                let pending = pending_store(expansion, &locals, output);
                counters::assert_update(fx, body, &[], &predicates, body.basic_blocks[block].terminator(),
                                        success, pending);
                fx.bcx.switch_to_block(success);
                block = *target;
            }
            TerminatorKind::Assert { cond, expected, msg, target, unwind }
                if matches!(&**msg, AssertKind::MisalignedPointerDereference { .. } | AssertKind::NullPointerDereference) =>
            {
                let flag = cond.place().and_then(|p| p.as_local()).and_then(|l| predicates[l.index()])
                    .unwrap_or_else(|| fail("missing pointer condition"));
                let success = fx.bcx.create_block();
                let failure = fx.bcx.create_block();
                let (yes, no) = if *expected { (success, failure) } else { (failure, success) };
                fx.bcx.ins().brif(flag, yes, &[], no, &[]);
                fx.bcx.switch_to_block(failure);
                let location = fx.get_caller_location(SourceInfo::outermost(span)).load_scalar(fx);
                if let AssertKind::MisalignedPointerDereference { required, found } = &**msg {
                    let mut load = |x: &Operand<'tcx>| {
                        read(fx, body, &locals, &[], &mut expansion.graph, x, tcx.types.usize)
                            .unwrap_or_else(|| fail("unsupported pointer panic argument")).0
                    };
                    let args = [load(required), load(found), location];
                    crate::base::codegen_panic_inner(fx, crate::base::RUSTLE_ALIGNMENT_PANIC,
                        &args, *unwind, span);
                } else {
                    crate::base::codegen_panic_inner(fx, crate::base::RUSTLE_NULL_PANIC,
                        &[location], *unwind, span);
                }
                fx.bcx.switch_to_block(success);
                block = *target;
            }
            TerminatorKind::Assert { cond, expected, msg, target, .. }
                if matches!(&**msg, AssertKind::BoundsCheck { .. })
                    && proven(fx, body, cond) == Some(*expected) =>
            {
                block = *target;
            }
            TerminatorKind::Assert { cond, expected, msg, target, unwind }
                if let AssertKind::BoundsCheck { len, index } = &**msg
                    && expansion.active.len() == 1 && !expansion.ref_fields.is_empty() =>
            {
                let flag = cond.place().filter(|p| p.projection.is_empty())
                    .and_then(|p| predicates[p.local.index()])
                    .unwrap_or_else(|| fail("missing index condition"));
                let success = fx.bcx.create_block();
                let failure = fx.bcx.create_block();
                let (yes, no) = if *expected { (success, failure) } else { (failure, success) };
                fx.bcx.ins().brif(flag, yes, &[], no, &[]);
                fx.bcx.switch_to_block(failure);
                let mut load = |x: &Operand<'tcx>| {
                    read(fx, body, &locals, &[], &mut expansion.graph, x, tcx.types.usize)
                        .unwrap_or_else(|| fail("unsupported panic argument")).0
                };
                let args = [load(index), load(len),
                    fx.get_caller_location(SourceInfo::outermost(span)).load_scalar(fx)];
                crate::base::codegen_panic_inner(fx, crate::base::RUSTLE_BOUNDS_PANIC,
                    &args, *unwind, span);
                fx.bcx.switch_to_block(success);
                block = *target;
            }
            TerminatorKind::Goto { target, .. } => block = *target,
            TerminatorKind::SwitchInt { discr, targets } => {
                if discr.constant().is_some() && discr.ty(body, tcx) == tcx.types.bool
                    && let Some(value) = proven(fx, body, discr)
                {
                    block = targets.target_for_value(u128::from(value));
                    continue;
                }
                if output.is_none() {
                    let (next, value) = loop_selection(fx, body, ty, expansion, &locals, &predicates,
                        discr, targets.target_for_value(1), targets.target_for_value(0), span)
                        .unwrap_or_else(|| fail("branches in non-inlined callees of a loop"));
                    locals[mir::RETURN_PLACE.index()] = Some(value);
                    block = next;
                    continue;
                }
                let Some(p) = discr.place() else { fail("expected a branch condition") };
                if !p.projection.is_empty() {
                    fail("expected a local branch condition");
                }
                let cond_ty = body.local_decls[p.local].ty;
                if counters::integer(cond_ty) {
                    // Optimized MIR can replace equality with a direct
                    // SwitchInt. Each extra successor costs one path split.
                    splits += targets.iter().count();
                    if splits > 32 {
                        fail("conditional expansion limit exceeded");
                    }
                    let value = locals[p.local.index()].unwrap_or_else(|| fail("missing integer condition")).0;
                    let mut switch = cranelift_frontend::Switch::new();
                    // For an exhaustive FpCategory match, MIR has an
                    // unreachable default. Reuse the Nan arm as default
                    // only after checking that all actual tags are covered.
                    let mut default_target = targets.otherwise();
                    let fallback = if matches!(
                        body.basic_blocks[default_target].terminator().kind, TerminatorKind::Unreachable
                    ) && let Some(Rvalue::Discriminant(src)) = definition(body, p.local)
                        && src.projection.is_empty()
                        && let Some(tags) = category_tags(tcx, body.local_decls[src.local].ty)
                        && tags.iter().all(|v| targets.iter().any(|(case, _)| case == *v))
                    {
                        Some(tags[0])
                    } else { None };
                    for (case, target) in targets.iter() {
                        if Some(case) == fallback {
                            default_target = target;
                            continue;
                        }
                        let entry = fx.bcx.create_block();
                        switch.set_entry(case, entry);
                        pending.push(Pending {
                            entry, body, block: target,
                            active: expansion.active.clone(),
                            callers: callers.clone(),
                            graph: expansion.graph.clone(),
                            locals: locals.clone(),
                            predicates: predicates.clone(),
                        });
                    }
                    let default = fx.bcx.create_block();
                    exit.get_or_insert_with(|| fx.bcx.create_block());
                    switch.emit(&mut fx.bcx, value, default);
                    fx.bcx.switch_to_block(default);
                    block = default_target;
                    continue;
                }
                if cond_ty != tcx.types.bool {
                    fail("expected a boolean condition");
                }
                if splits >= 32 {
                    fail("conditional expansion limit exceeded");
                }
                splits += 1;
                let cond = predicates[p.local.index()].unwrap_or_else(|| fail("missing condition"));
                let yes = fx.bcx.create_block();
                let no = fx.bcx.create_block();
                exit.get_or_insert_with(|| fx.bcx.create_block());
                fx.bcx.ins().brif(cond, yes, &[], no, &[]);
                pending.push(Pending {
                    entry: no,
                    body,
                    active: expansion.active.clone(),
                    callers: callers.clone(),
                    block: targets.target_for_value(0),
                    graph: expansion.graph.clone(),
                    locals: locals.clone(),
                    predicates: predicates.clone(),
                });
                fx.bcx.switch_to_block(yes);
                block = targets.target_for_value(1);
            }
            TerminatorKind::Call { target: Some(next), .. } => block = *next,
            _ => fail("unsupported control flow"),
        }
    }
}

// An all-Const unit function or reverse wrapper has no input tangents
// or adjoints. The primal may still have observable side effects.
// Invoke the actual function once, even when the input tuple is empty.
fn inactive_primal<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, instance: Instance<'tcx>, body: &Body<'tcx>,
    tuple: CValue<'tcx>, ret: CPlace<'tcx>, activity: DiffActivity, span: Span,
) -> Option<()> {
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { return None };
    let result = body.local_decls[mir::RETURN_PLACE].ty;
    let seeded = match activity {
        DiffActivity::None if result.is_unit() => false,
        DiffActivity::Active | DiffActivity::ActiveOnly
            if matches!(result.kind(), ty::Float(FloatTy::F32 | FloatTy::F64)) => true,
        _ => return None,
    };
    let keep = activity == DiffActivity::Active;
    // Pass references without reading their targets. In particular a
    // zero-length slice need not point at any accessible element.
    let scalar = |t: Ty<'tcx>| counters::integer(t)
        || matches!(*t.kind(), ty::Bool | ty::Float(FloatTy::F32 | FloatTy::F64));
    // The wrapper's trailing reverse seed has no input gradient to
    // influence. Check its type but never forward it to the primal.
    if ret.layout().ty != if keep { result } else { fx.tcx.types.unit }
        || fields.len() != body.arg_count + usize::from(seeded)
        || (seeded && fields[body.arg_count] != result)
        || body.args_iter().enumerate().any(|(i, arg)| fields[i] != body.local_decls[arg].ty
            || !(scalar(fields[i]) || matches!(*fields[i].kind(), ty::Ref(_, t, _)
                if scalar(t) || matches!(*t.kind(), ty::Slice(e) | ty::Array(e, _) if scalar(e)))))
    {
        return None;
    }
    let callee = fx.get_function_ref(instance);
    let sig = &fx.bcx.func.dfg.signatures[fx.bcx.func.dfg.ext_funcs[callee].signature];
    if sig.returns.len() != usize::from(seeded)
        || (seeded && Some(sig.returns[0].value_type) != fx.clif_type(result))
    {
        return None;
    }
    // A slice occupies a pointer and a length. Validate the complete
    // flattened ABI before constructing any arguments.
    let mut params = sig.params.iter().map(|p| p.value_type);
    for i in 0..body.arg_count {
        if let Some((ptr, len)) = fx.clif_pair_type(fields[i]) {
            if params.next()? != ptr || params.next()? != len { return None; }
        } else if params.next()? != fx.clif_type(fields[i])? {
            return None;
        }
    }
    if params.next().is_some() { return None; }
    let mut args = Vec::with_capacity(sig.params.len());
    if !fields.is_empty() {
        let (ptr, _) = tuple.force_stack(fx);
        let tuple = CValue::by_ref(ptr, tuple.layout());
        for i in 0..body.arg_count {
            let arg = tuple.value_field(fx, FieldIdx::from_usize(i));
            if fx.clif_pair_type(fields[i]).is_some() {
                let (ptr, len) = arg.load_scalar_pair(fx);
                args.extend([ptr, len]);
            } else {
                args.push(arg.load_scalar(fx));
            }
        }
    }
    let out = crate::abi::codegen_call_with_unwind_action(fx, span, crate::abi::CallTarget::Direct(callee),
        mir::UnwindAction::Continue, &args, None);
    if keep { ret.write_cvalue(fx, CValue::by_val(out[0], ret.layout())); }
    Some(())
}

// The integer type tree marks values known to be purely integral as
// inactive (Enzyme ActivityAnalysis::isConstantValue). A Duplicated
// integer reference still occupies a shadow argument, but adds nothing
// to it. Run the original primal to preserve overflow and panic behavior.
fn integer_primal<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, instance: Instance<'tcx>, body: &Body<'tcx>, ty: Ty<'tcx>,
    tuple: CValue<'tcx>, ret: CPlace<'tcx>, keep: bool, span: Span,
) -> Option<()> {
    let tcx = fx.tcx;
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { return None };
    if fields.len() != 2 * body.arg_count + 1 || fields[2 * body.arg_count] != ty
        || ret.layout().ty != if keep { ty } else { tcx.types.unit }
        || rustc_data_structures::graph::is_cyclic(&body.basic_blocks)
    {
        return None;
    }
    for (i, arg) in body.args_iter().enumerate() {
        if fields[2*i] != body.local_decls[arg].ty || !shared_scalar(fields[2*i], ty)
            || !matches!(*fields[2*i+1].kind(), ty::Ref(_, t, m) if t == ty && m.is_mut())
        {
            return None;
        }
    }
    // Do not classify bitcasts, calls through arbitrary helpers, writes or
    // arithmetic involving floating-point intermediates as integer-only.
    for block in body.basic_blocks.iter() {
        for stmt in &block.statements {
            match &stmt.kind {
                StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop => {}
                StatementKind::Assign(a) if a.0.projection.is_empty() => match &a.1 {
                    Rvalue::Use(x, _) if x.ty(body, tcx) == ty => {}
                    Rvalue::BinaryOp(BinOp::Add | BinOp::Sub | BinOp::Mul
                        | BinOp::AddWithOverflow | BinOp::SubWithOverflow | BinOp::MulWithOverflow, pair)
                        if pair.0.ty(body, tcx) == ty && pair.1.ty(body, tcx) == ty => {}
                    _ => return None,
                },
                _ => return None,
            }
        }
        match &block.terminator().kind {
            TerminatorKind::Return | TerminatorKind::Goto { .. } => {}
            TerminatorKind::Assert { msg, .. } if matches!(&**msg,
                AssertKind::Overflow(BinOp::Add | BinOp::Sub | BinOp::Mul, ..)) => {}
            TerminatorKind::Call { func, args, destination, .. } if destination.projection.is_empty() => {
                let (id, _) = func.const_fn_def()?;
                let lang = tcx.lang_items();
                let parent = tcx.trait_of_assoc(id)?;
                if ![lang.add_trait(), lang.sub_trait(), lang.mul_trait()].contains(&Some(parent))
                    || args.len() != 2 || !args.iter().all(|a| {
                        let t = a.node.ty(body, tcx);
                        t == ty || shared_scalar(t, ty)
                    })
                {
                    return None;
                }
            }
            _ => return None,
        }
    }
    let callee = fx.get_function_ref(instance);
    let sig = &fx.bcx.func.dfg.signatures[fx.bcx.func.dfg.ext_funcs[callee].signature];
    if sig.params.len() != body.arg_count || sig.params.iter().any(|a| a.value_type != fx.pointer_type)
        || sig.returns.len() != 1 || sig.returns[0].value_type != fx.clif_type(ty)?
    {
        return None;
    }
    let (ptr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(ptr, tuple.layout());
    let args = (0..body.arg_count).map(|i| {
        tuple.value_field(fx, FieldIdx::from_usize(2*i)).load_scalar(fx)
    }).collect::<Vec<_>>();
    let out = crate::abi::codegen_call_with_unwind_action(fx, span, crate::abi::CallTarget::Direct(callee),
        mir::UnwindAction::Continue, &args, None);
    if keep { ret.write_cvalue(fx, CValue::by_val(out[0], ret.layout())); }
    Some(())
}

pub(super) fn differentiate<'tcx>(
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
    let attributes = |id: DefId| find_attr!(tcx, id, RustcAutodiff(attr) => attr.clone()).flatten();
    let Some(attrs) = attributes(diff).or_else(|| attributes(resolve_item(fx, diff_ty)?.def_id())) else {
        fail("expected a generated autodiff wrapper")
    };
    use DiffActivity::{Active, ActiveOnly, Const, Dual, DualOnly, Duplicated};
    let reverse = attrs.mode.is_rev();
    let active = if reverse { Active } else { Dual };
    let active_count = attrs.input_activity.iter().filter(|a| **a == active).count();
    let duplicated = attrs.input_activity.iter().filter(|a| **a == Duplicated).count();
    let width = attrs.width as usize;
    if attrs.mode.is_fwd() && width == 1 && attrs.ret_activity == DiffActivity::None
        && attrs.input_activity.iter().copied().eq([Dual; 4]) && ret.layout().ty.is_unit()
        && matches!(tuple.layout().ty.kind(), ty::Tuple(fields) if fields.len() == 8
            && matches!(*fields[2].kind(), ty::Ref(_, a, m) if m.is_mut() && matches!(a.kind(), ty::Array(..))))
    {
        let instance = primal(fx, source).unwrap_or_else(|| fail("expected a known primal function"));
        hessian::forward_reverse(fx, instance, tuple)
            .unwrap_or_else(|| fail("unsupported forward-over-reverse wrapper"));
        return;
    }
    if attrs.mode.is_fwd() && (1..=16).contains(&width) && attrs.ret_activity == DiffActivity::None
        && ret.layout().ty.is_unit() && attrs.input_activity.len() == 2
        && attrs.input_activity[0] == attrs.input_activity[1]
        && matches!(attrs.input_activity[0], Dual | DiffActivity::Dualv)
        && matches!(tuple.layout().ty.kind(), ty::Tuple(fields) if !fields.is_empty()
            && matches!(*fields[fields.len() - 1].kind(), ty::Ref(_, t, _) if matches!(t.kind(), ty::Slice(_))))
    {
        let instance = primal(fx, source).unwrap_or_else(|| fail("expected a known primal function"));
        stores::forward(fx, instance, tuple, width, attrs.input_activity[0] == DiffActivity::Dualv, span)
            .unwrap_or_else(|| fail("unsupported forward slice stores"));
        return;
    }
    if reverse && (1..=16).contains(&width) && attrs.ret_activity == DiffActivity::None
        && attrs.input_activity.iter().copied().eq([Duplicated, Const, Duplicated])
        && matches!(tuple.layout().ty.kind(), ty::Tuple(fields) if !fields.is_empty()
            && matches!(*fields[0].kind(), ty::Ref(_, t, _) if matches!(t.kind(), ty::Array(..)))
            && matches!(*fields[fields.len() - 1].kind(), ty::Ref(_, t, _) if matches!(t.kind(), ty::Array(..))))
    {
        reductions::lower(fx, source, tuple, ret, width)
            .unwrap_or_else(|| fail("unsupported array reduction"));
        return;
    }
    if !(1..=16).contains(&width) || (reverse && width != 1) {
        fail("expected forward width 1 through 16 or reverse width 1");
    }
    if !(reverse || attrs.mode.is_fwd())
        || !attrs.input_activity.iter().all(|a| *a == active || *a == Const || (reverse && *a == Duplicated))
    {
        fail("expected scalar activities");
    }
    let stored = attrs.ret_activity == DiffActivity::None;
    let forward_store = stored && !reverse;
    let no_derivatives = (stored || reverse) && width == 1 && attrs.input_activity.iter().all(|a| *a == Const);
    if reverse {
        if (!no_derivatives && active_count + duplicated == 0)
            || !(stored || matches!(attrs.ret_activity, Active | ActiveOnly))
        {
            fail("reverse mode requires an Active input and an Active or ActiveOnly result");
        }
    } else if !stored && !matches!(attrs.ret_activity, Dual | DualOnly)
        && !(width == 1 && attrs.ret_activity == Const)
    {
        // The pinned macro's nested-function example uses Const to return
        // only the tangent. Its scalar result cannot carry multiple lanes.
        fail("expected a Dual, DualOnly or single-direction Const result");
    }
    let Some(instance) = primal(fx, source) else { fail("expected a known primal function") };
    let def = instance.def_id();
    // A derivative wrapper can inline across crate boundaries. Require
    // the actual MIR for the primal, even when its symbol is linkable.
    if !matches!(tcx.def_kind(def), rustc_hir::def::DefKind::Fn | rustc_hir::def::DefKind::AssocFn)
        || !tcx.is_mir_available(def)
    {
        fail("expected a function with available MIR");
    }
    let original = tcx.optimized_mir(def);
    // The wrapper may be inlined into a nongeneric caller. Use the actual
    // primal instance, not the caller's substitutions, for every MIR type.
    let specialized;
    let body = if tcx.generics_of(def).count() != 0 {
        use rustc_middle::ty::layout::HasTypingEnv as _;
        specialized = instance.try_instantiate_mir_and_normalize_erasing_regions(
            tcx, fx.typing_env(), ty::EarlyBinder::bind(tcx, original.clone()),
        ).unwrap_or_else(|_| fail("could not specialize primal MIR"));
        &specialized
    } else {
        original
    };
    if no_derivatives && attrs.input_activity.len() == body.arg_count {
        inactive_primal(fx, instance, body, tuple, ret, attrs.ret_activity, span)
            .unwrap_or_else(|| fail("expected supported Const arguments and a scalar or unit result"));
        return;
    }
    let mut ty = body.local_decls[mir::RETURN_PLACE].ty;
    let mut destination = None;
    let scalar_update_body = |arg: Option<mir::Local>, scalar: Ty<'tcx>| {
        body.args_iter().all(|other| {
            let t = body.local_decls[other].ty;
            Some(other) == arg || t == scalar || shared_scalar(t, scalar)
                || t == tcx.types.bool || counters::integer(t)
        }) && body.basic_blocks.iter().all(|bb| match &bb.terminator().kind {
            TerminatorKind::Return | TerminatorKind::Goto { .. } | TerminatorKind::SwitchInt { .. } => true,
            TerminatorKind::Assert { msg, .. } => counters::integer_assertion(msg),
            TerminatorKind::Call { target: Some(_), unwind, .. } =>
                !matches!(unwind, mir::UnwindAction::Cleanup(_)),
            _ => false,
        })
    };
    if stored {
        if !ty.is_unit() {
            fail("expected a unit primal result");
        }
        // Rust's exclusive borrow permits local SSA updates without alias
        // tracking. Reject extra destinations and all pointer arguments.
        for arg in body.args_iter() {
            if let ty::Ref(_, target, mutability) = *body.local_decls[arg].ty.kind()
                && mutability.is_mut()
            {
                if forward_store && attrs.input_activity.get(arg.index() - 1) != Some(&Dual) {
                    fail("expected a Dual scalar output");
                }
                if destination.replace(arg).is_some() {
                    fail("expected one mutable output reference");
                }
                ty = target;
            }
        }
        if destination.is_none() {
            fail("expected one mutable output reference");
        }
    } else {
        // The exclusive scalar can be written by an assignment or be
        // the destination of a scalar call before MIR inlining.
        destination = body.args_iter().find(|&arg| {
            matches!(*body.local_decls[arg].ty.kind(), ty::Ref(_, target, m)
                if target == ty && m.is_mut())
                && attrs.input_activity.get(arg.index() - 1) == Some(if reverse { &Duplicated } else { &Dual })
                && scalar_update_body(Some(arg), ty)
                && body.basic_blocks.iter().any(|bb| {
                    let writes = |p: Place<'tcx>| p.local == arg
                        && matches!(p.projection.as_ref(), [PlaceElem::Deref]);
                    bb.statements.iter().any(|s| matches!(&s.kind, StatementKind::Assign(a) if writes(a.0)))
                        || matches!(&bb.terminator().kind, TerminatorKind::Call { destination, .. }
                            if writes(*destination))
                })
        });
    }
    // Integer-only derivatives call the original primal. Unlike inactive
    // loop counters, they need no conversion of a 128-bit value to a float.
    // integer_primal checks for an exact direct return ABI before the call.
    if reverse && !stored && ty.is_integral() && duplicated == body.arg_count
        && attrs.input_activity.len() == body.arg_count
    {
        integer_primal(fx, instance, body, ty, tuple, ret, attrs.ret_activity == Active, span)
            .unwrap_or_else(|| fail("expected purely integral arithmetic on shared references"));
        return;
    }
    let extended = matches!(*ty.kind(), ty::Float(FloatTy::F16 | FloatTy::F128));
    if extended {
        // Other paths (math intrinsics, loops and dynamic indexing) still
        // require native f32/f64 operations. Reject them before emitting IR.
        let first = &body.basic_blocks[mir::START_BLOCK];
        if !reverse || stored || duplicated != body.arg_count
            || !body.args_iter().all(|arg| matches!(*body.local_decls[arg].ty.kind(), ty::Ref(_, t, _) if t == ty))
            || !matches!(first.terminator().kind, TerminatorKind::Return)
            || first.statements.iter().any(|s| match &s.kind {
                StatementKind::StorageLive(_) | StatementKind::StorageDead(_) | StatementKind::Nop => false,
                StatementKind::Assign(a) => body.local_decls[a.0.local].ty != ty || !matches!(&a.1,
                    Rvalue::Use(..) | Rvalue::UnaryOp(UnOp::Neg, _)
                    | Rvalue::BinaryOp(BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div, _)),
                _ => true,
            })
        {
            fail("expected straight-line f16 or f128 arithmetic on Duplicated inputs");
        }
    }
    let vector = body.arg_count == 1 && !stored
        && matches!(attrs.input_activity.first(), Some(Duplicated | Dual))
        && matches!(*body.local_decls[mir::Local::from_usize(1)].ty.kind(), ty::Ref(_, target, m)
            if !m.is_mut() && vector_element(tcx, target) == Some(ty));
    if vector && !is_slice_sum(tcx, body, false) {
        fail("expected a whole Vec iterator sum");
    }
    let mixed = mixed_float_body(body);
    if (!extended && ty != tcx.types.f32 && ty != tcx.types.f64)
        || body.arg_count != attrs.input_activity.len()
        || body.args_iter().zip(attrs.input_activity.iter()).any(|(arg, activity)| {
            let arg_ty = body.local_decls[arg].ty;
            // Do not speculate a union read across a branch, or accept
            // writes, nested projections, or a union passed by value.
            if union_scalar(tcx, arg_ty, ty).is_some() {
                return stored || !matches!(*activity, Duplicated | Dual)
                    || body.basic_blocks.len() != 1
                    || !matches!(body.basic_blocks[mir::START_BLOCK].terminator().kind,
                                 TerminatorKind::Return);
            }
            if matches!(*arg_ty.kind(), ty::Ref(_, t, _) if scalar_box(t, ty))
                && (stored || *activity != Duplicated)
            {
                return true;
            }
            if stored && matches!(arg_ty.kind(), ty::RawPtr(..)) {
                return true;
            }
            if mixed && matches!(*activity, Const | Dual | Duplicated)
                && matches!(*arg_ty.kind(), ty::Ref(_, t, m) if !m.is_mut()
                    && (native_float(t) || matches!(*t.kind(), ty::Slice(e) if native_float(e))))
            {
                return false;
            }
            if *activity == Const && let ty::Ref(_, target, m) = *arg_ty.kind() {
                // A shared scalar, tuple or fixed array uses the same
                // projections as a borrowed record, with zero shadow lanes.
                // Keep mutable inputs and specialized shadow ABIs separate.
                if m.is_mut() || scalar_box(target, ty) || slice_header(tcx, target, ty) {
                    return true;
                }
                if let ty::Slice(element) = *target.kind() {
                    return element != ty && !(native_float(ty)
                        && (record_type(element) || counters::integer(element) || element == tcx.types.bool));
                }
                if let ty::Array(element, n) = *target.kind()
                    && (element == tcx.types.bool || counters::integer(element))
                    && matches!(n.try_to_target_usize(tcx), Some(1..=32))
                {
                    return false;
                }
                return !reference_input(tcx, arg_ty, ty);
            }
            if *activity == Const && unused_marker(tcx, body, arg) { return false; }
            if *activity == Dual && value_record(arg_ty) { return false; }
            if *activity == Const && value_record(arg_ty)
                && !crate::FullyMonomorphizedLayoutCx(tcx).layout_of(arg_ty).is_zst()
                && !arg_ty.needs_drop(tcx, ty::TypingEnv::fully_monomorphized())
            {
                return false;
            }
            if *activity == Duplicated || (*activity == Dual && matches!(arg_ty.kind(), ty::Ref(..))) {
                return !reference_input(tcx, arg_ty, ty);
            }
            !(mixed && native_float(arg_ty)) && arg_ty != ty
                && !(*activity == Const && (arg_ty == tcx.types.bool || counters::integer(arg_ty)))
        })
    {
        fail("expected matching scalar f32 or f64 inputs and result");
    }
    let has_refs = body.args_iter().any(|arg| value_record(body.local_decls[arg].ty) || matches!(body.local_decls[arg].ty.kind(), ty::Ref(..) | ty::RawPtr(..)));
    let mut dims = Vec::new();
    // A shared scalar is a read-only loop input. Only the single
    // exclusive scalar may be the destination of an assignment.
    if has_refs && rustc_data_structures::graph::is_cyclic(&body.basic_blocks)
        && !scalar_update_body(destination, ty)
    {
        let input = body.args_iter().next().unwrap();
        let ty::Ref(_, mut element, _) = *body.local_decls[input].ty.kind() else {
            fail("expected a fixed array reference");
        };
        let mut size = 1;
        while let ty::Array(inner, n) = *element.kind() {
            let n = n.try_to_target_usize(tcx).unwrap_or(0);
            if n == 0 || n > 128 / size || dims.len() >= 8 {
                fail("array loop size limit exceeded");
            }
            dims.push(n);
            size *= n;
            element = inner;
        }
        if stored || body.arg_count != 1 || dims.is_empty() || element != ty {
            fail("expected a single fixed array for a reference loop");
        }
    }
    let keep_primal = attrs.ret_activity == active || forward_store;
    let outputs = (if reverse { active_count } else { width }) + usize::from(keep_primal);
    let result_ty = ret.layout().ty;
    if forward_store {
        if !result_ty.is_unit() { fail("expected a unit forward store"); }
    } else if reverse && mixed {
        let mut expected = Vec::new();
        if keep_primal { expected.push(ty); }
        for (arg, activity) in body.args_iter().zip(attrs.input_activity.iter()) {
            if *activity == Active { expected.push(body.local_decls[arg].ty); }
        }
        let matches = if expected.len() == 1 {
            result_ty == expected[0]
        } else {
            matches!(result_ty.kind(), ty::Tuple(fields)
                if fields.len() == expected.len() && (0..expected.len()).all(|i| fields[i] == expected[i]))
        };
        if !matches { fail("result does not match mixed-precision activities"); }
    } else if width > 1 {
        let ty::Array(elem, _) = *result_ty.kind() else { fail("expected a tangent array") };
        if elem != ty || ret.layout().fields.count() != outputs {
            fail("array does not match derivative width");
        }
    } else if outputs > 1 {
        if !matches!(result_ty.kind(), ty::Tuple(fields)
            if fields.len() == outputs && (0..outputs).all(|i| fields[i] == ty))
        {
            fail("result tuple does not match derivative activities");
        }
    } else if outputs == 0 {
        if !result_ty.is_unit() {
            fail("expected a unit result for in-place gradients");
        }
    } else if result_ty != ty {
        fail("expected a scalar tangent result");
    }
    let ty::Tuple(fields) = tuple.layout().ty.kind() else { fail("expected an argument tuple") };
    let count = body.arg_count + if reverse { duplicated + usize::from(!stored) } else { active_count * width };
    let mut position = 0;
    for (arg, activity) in body.args_iter().zip(attrs.input_activity.iter()) {
        if position >= fields.len() || fields[position] != body.local_decls[arg].ty {
            fail("primal tuple argument type mismatch");
        }
        position += 1;
        if *activity == Duplicated {
            if position >= fields.len()
                || !matches!((*body.local_decls[arg].ty.kind(), *fields[position].kind()),
                    (ty::Ref(_, inner, _), ty::Ref(_, t, m))
                    | (ty::RawPtr(inner, _), ty::RawPtr(t, m)) if t == inner && m.is_mut())
            {
                fail("expected matching mutable shadow");
            }
            position += 1;
        } else if !reverse && *activity == active {
            for _ in 0..width {
                if position >= fields.len() || fields[position] != body.local_decls[arg].ty {
                    fail("direction seed type mismatch");
                }
                position += 1;
            }
        }
    }
    if fields.len() != count || (reverse && !stored && fields[position] != ty) {
        fail("argument tuple does not match derivative activities");
    }
    let (ptr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(ptr, tuple.layout());
    let mut index = 0;
    let mut next = |fx: &mut FunctionCx<'_, '_, 'tcx>| {
        let field = tuple.value_field(fx, FieldIdx::from_usize(index));
        index += 1;
        field
    };
    let mut expansion = Expansion {
        destination, active: Vec::new(), remaining: 256, graph: Graph::default(),
        ref_fields: if !has_refs { Vec::new() } else { vec![RefFields::default(); body.arg_count + 1] },
    };
    let mut inputs = Vec::with_capacity(body.arg_count);
    let mut gradients = Vec::with_capacity(active_count);
    let mut shadows = Vec::with_capacity(duplicated);
    let mut memory = None;
    let mut forward_memory = Vec::new();
    let mut heads = Vec::new();
    let mut directions = vec![Vec::new(); if reverse { 0 } else { width }];
    for (arg, activity) in body.args_iter().zip(attrs.input_activity.iter()) {
        if let ty::Ref(_, target, _) = *body.local_decls[arg].ty.kind()
            && vector
        {
            let slots = &mut expansion.ref_fields[arg.index()].slices;
            for _ in 0..=width {
                let address = next(fx).load_scalar(fx);
                slots.push(vector_slice(fx, target, address)
                    .unwrap_or_else(|| fail("unsupported Vec representation")));
            }
            inputs.push(ScalarValue(slots[0].0, None));
            continue;
        }
        if let ty::Ref(_, target, _) = *body.local_decls[arg].ty.kind()
            && slice_header(tcx, target, ty)
        {
            if !is_slice_sum(tcx, body, true) { fail("unsupported slice header operation"); }
            let slots = &mut expansion.ref_fields[arg.index()].slices;
            for _ in 0..=width {
                let (ptr, len) = next(fx).load_scalar_pair(fx);
                let place = CPlace::for_ptr_with_extra(Pointer::new(ptr), len, fx.layout_of(target));
                heads.push(place.place_field(fx, FieldIdx::from_usize(0)));
                let (tail, n) = place.place_field(fx, FieldIdx::from_usize(1)).to_ptr_unsized();
                slots.push((tail.get_addr(fx), n));
            }
            inputs.push(ScalarValue(slots[0].0, None));
            continue;
        }
        if matches!(*body.local_decls[arg].ty.kind(), ty::Ref(_, target, _) if matches!(target.kind(), ty::Slice(_))) {
            let slots = &mut expansion.ref_fields[arg.index()].slices;
            let shadows = if *activity == Const { 0 } else { width };
            for _ in 0..=shadows {
                slots.push(next(fx).load_scalar_pair(fx));
            }
            inputs.push(ScalarValue(slots[0].0, None));
            continue;
        }
        let arg_ty = body.local_decls[arg].ty;
        let by_value = matches!(*activity, Dual | Const) && value_record(arg_ty);
        // The wrapper owns a tuple with both the primal and its tangents.
        // Spill register pairs to let projections use the Rust field layout.
        let primal_arg = next(fx);
        if *activity == Const && primal_arg.layout().is_zst() {
            // Preserve the MIR local index without a load or derivative
            // node. The unused_marker check precludes reading this slot.
            inputs.push(ScalarValue(fx.bcx.ins().iconst(types::I8, 0), None));
            continue;
        }
        let x = if by_value {
            primal_arg.force_stack(fx).0.get_addr(fx)
        } else {
            primal_arg.load_scalar(fx)
        };
        if let ty::Ref(_, target, _) = *body.local_decls[arg].ty.kind() && scalar_box(target, ty) {
            let layout = fx.layout_of(target);
            let pointer = |fx: &mut FunctionCx<'_, '_, 'tcx>, addr: Value| {
                let slot = CPlace::for_ptr(Pointer::new(addr), layout)
                    .place_field(fx, FieldIdx::from_usize(0));
                if slot.layout().size.bytes() != u64::from(fx.pointer_type.bytes()) {
                    fail("expected a thin Box pointer");
                }
                slot.to_cvalue(fx).load_scalar(fx)
            };
            let shadow = next(fx).load_scalar(fx);
            expansion.ref_fields[arg.index()].raw_shadow = Some(pointer(fx, shadow));
            inputs.push(ScalarValue(pointer(fx, x), None));
            continue;
        }
        if matches!(body.local_decls[arg].ty.kind(), ty::RawPtr(..)) {
            expansion.ref_fields[arg.index()].raw_shadow = Some(next(fx).load_scalar(fx));
            inputs.push(ScalarValue(x, None));
            continue;
        }
        if let Some(target) = match *arg_ty.kind() {
            ty::Ref(_, target, _) => Some(target),
            _ if by_value => Some(arg_ty),
            _ => None,
        } {
            // Both macro versions place each direction's reference after
            // its primal. Graph inputs are field-major, so transpose here.
            let layout = fx.layout_of(target);
            let primal = CPlace::for_ptr(Pointer::new(x), layout);
            // A Const reference has no shadow in the wrapper tuple.
            let lanes = if *activity == Const { 0 } else { width };
            let slots: Vec<_> = (0..lanes)
                .map(|_| {
                    let seed = next(fx);
                    let ptr = if by_value { seed.force_stack(fx).0 } else { Pointer::new(seed.load_scalar(fx)) };
                    CPlace::for_ptr(ptr, layout)
                }).collect();
            if !reverse && destination == Some(arg) {
                // Include the previous output and its tangents as graph
                // inputs. A path with no write must preserve every lane.
                forward_memory.push(primal);
                forward_memory.extend(slots.iter().copied());
            }
            // A borrowed scalar can have the other precision on the
            // straight-line cast path. Its primal and shadow retain that type.
            let scalar_target = target == ty || (mixed && native_float(target));
            let mut keys = None;
            let count = if !dims.is_empty() {
                let count = dims.iter().product::<u64>() as usize;
                let mut paths = Vec::with_capacity(count);
                for i in 0..count {
                    let mut path = Vec::with_capacity(dims.len());
                    let mut index = i as u64;
                    for &n in dims.iter().rev() {
                        path.push(RecordStep::Index(index % n));
                        index /= n;
                    }
                    path.reverse();
                    paths.push(path);
                }
                keys = Some(paths);
                count
            } else if scalar_target {
                1
            } else if !matches!(*target.kind(), ty::Array(elem, _) if elem == ty) {
                use mir::visit::{PlaceContext, VisitPlacesWith, Visitor};
                let mut used = Vec::new();
                VisitPlacesWith(|p: Place<'tcx>, _: PlaceContext| {
                    if p.local != arg { return; }
                    let projected = p.ty(body, tcx).ty;
                    let field_ty = if record_type(target)
                        && (counters::integer(projected) || projected == tcx.types.bool
                            || (mixed && native_float(projected)))
                    {
                        projected
                    } else {
                        ty
                    };
                    if let Some(key) = record_field(fx, body, p, field_ty)
                        && !used.contains(&key)
                    {
                        if used.len() >= 32 { fail("too many active record fields"); }
                        used.push(key);
                    }
                }).visit_body(body);
                let n = used.len();
                keys = Some(used);
                n
            } else {
                layout.fields.count()
            };
            for i in 0..count {
                let field = |fx: &mut FunctionCx<'_, '_, 'tcx>, place: CPlace<'tcx>| {
                    if scalar_target {
                        place
                    } else if let Some(keys) = &keys {
                        let mut selected = place;
                        for &step in &keys[i] {
                            selected = match step {
                                RecordStep::SharedScalar => {
                                    let addr = selected.to_cvalue(fx).load_scalar(fx);
                                    CPlace::for_ptr(Pointer::new(addr), fx.layout_of(ty))
                                }
                                RecordStep::Field(field) => selected.place_field(fx, field),
                                RecordStep::DynamicIndex { .. } => {
                                    let zero = fx.bcx.ins().iconst(fx.pointer_type, 0);
                                    selected.place_index(fx, zero)
                                }
                                RecordStep::Index(offset) => {
                                    let index = fx.bcx.ins().iconst(fx.pointer_type, offset as i64);
                                    selected.place_index(fx, index)
                                }
                            };
                        }
                        selected
                    } else if matches!(target.kind(), ty::Array(..)) {
                        let index = fx.bcx.ins().iconst(fx.pointer_type, i as i64);
                        place.place_index(fx, index)
                    } else {
                        place.place_field(fx, FieldIdx::from_usize(i))
                    }
                };
                let member = field(fx, primal);
                if let Some(paths) = &keys && dynamic_path(&paths[i]) {
                    // The wrapper supplies references to the whole record.
                    // Compute field addresses now, leaving indexing and
                    // bounds checks on the path that actually reads it.
                    let mut lanes = vec![member.to_ptr().get_addr(fx)];
                    if native_float(member.layout().ty) {
                        for &slot in &slots {
                            lanes.push(field(fx, slot).to_ptr().get_addr(fx));
                        }
                    }
                    expansion.ref_fields[arg.index()].arrays.push((paths[i].clone(), lanes));
                    continue;
                }
                let scalar = member.to_cvalue(fx).load_scalar(fx);
                if counters::integer(member.layout().ty) || member.layout().ty == tcx.types.bool {
                    // Inactive controls live in the same path table, but
                    // consume no graph node, direction or shadow access.
                    expansion.ref_fields[arg.index()].values.push(ScalarValue(scalar, None));
                    continue;
                }
                let input = if *activity == Const {
                    ScalarValue(scalar, None)
                } else {
                    expansion.graph.input(scalar)
                };
                if reverse && *activity != Const {
                    let shadow = field(fx, slots[0]);
                    if destination == Some(arg) {
                        memory = Some((primal, input, shadow.to_cvalue(fx).load_scalar(fx)));
                    }
                    shadows.push((input, shadow));
                } else {
                    for (lane, &slot) in directions.iter_mut().zip(&slots) {
                        lane.push(field(fx, slot).to_cvalue(fx).load_scalar(fx));
                    }
                }
                if scalar_target {
                    inputs.push(input);
                } else {
                    expansion.ref_fields[arg.index()].values.push(input);
                }
            }
            if !scalar_target {
                if let Some(paths) = &mut keys {
                    paths.retain(|p| !dynamic_path(p));
                }
                expansion.ref_fields[arg.index()].keys = keys;
                // Only the projected scalar fields can be read by the body.
                inputs.push(ScalarValue(x, None));
            }
        } else if *activity == active {
            let input = expansion.graph.input(x);
            if reverse {
                gradients.push(input);
            } else {
                // Each input is followed by all of its direction seeds.
                for lane in &mut directions {
                    lane.push(next(fx).load_scalar(fx));
                }
            }
            inputs.push(input);
        } else {
            inputs.push(ScalarValue(x, None));
        }
    }
    let seed = if reverse && !stored {
        Some(next(fx).load_scalar(fx))
    } else if let Some((_, _, seed)) = memory {
        Some(seed)
    } else {
        None
    };
    let output = Output { ret, seed, gradients, shadows, memory, forward_memory, directions, keep_primal };
    if !dims.is_empty() {
        let value = arrays::evaluate_array(fx, body, ty, &dims, &expansion.ref_fields[1].values, &mut expansion.graph)
            .unwrap_or_else(|| fail("unsupported fixed array loop"));
        emit_result(fx, ty, value, &mut expansion.graph, &output);
        return;
    }
    if stored && body.arg_count == 2 && destination.is_some_and(|d| d.index() == 2)
        && matches!(*body.local_decls[mir::Local::from_usize(1)].ty.kind(), ty::Ref(_, target, _)
            if matches!(*target.kind(), ty::Array(elem, _) if elem == ty))
        && body.basic_blocks[mir::START_BLOCK].statements.iter().any(|s| matches!(&s.kind,
            StatementKind::Assign(a) if matches!(&a.1, Rvalue::Repeat(..))))
    {
        let result = reductions::local_sum(fx, body, ty, &expansion.ref_fields[1].values, &mut expansion.graph)
            .unwrap_or_else(|| fail("unsupported local array reduction"));
        emit_result(fx, ty, result, &mut expansion.graph, &output);
        return;
    }
    if body.arg_count == 1 && has_refs && !expansion.ref_fields[1].slices.is_empty()
        && (vector || !heads.is_empty()
            || (matches!(*body.local_decls[mir::Local::from_usize(1)].ty.kind(),
                ty::Ref(_, t, _) if matches!(*t.kind(), ty::Slice(e) if e == ty))
                && is_slice_sum(tcx, body, false)))
    {
        slice_sum(fx, ty, &expansion.ref_fields[1].slices, &heads, &output);
        return;
    }
    let _ = evaluate(fx, def, ty, inputs, &mut expansion, span, Some(&output), body);
}

struct Output<'tcx> {
    ret: CPlace<'tcx>,
    seed: Option<Value>,
    gradients: Vec<ScalarValue>,
    shadows: Vec<(ScalarValue, CPlace<'tcx>)>,
    memory: Option<(CPlace<'tcx>, ScalarValue, Value)>,
    directions: Vec<Vec<Value>>,
    forward_memory: Vec<CPlace<'tcx>>,
    keep_primal: bool,
}

// Preserve completed writes if a later operation panics. The
// derivative/shadow is only defined and committed on normal return.
fn pending_store<'tcx>(
    expansion: &Expansion, locals: &[Option<ScalarValue>], output: Option<&Output<'tcx>>,
) -> Option<(CPlace<'tcx>, Value)> {
    if expansion.active.len() != 1 { return None; }
    let dst = expansion.destination?;
    let output = output?;
    let place = output.memory.map(|m| m.0).or_else(|| output.forward_memory.first().copied())?;
    Some((place, locals[dst.index()]?.0))
}

fn emit_result<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    ty: Ty<'tcx>,
    result: ScalarValue,
    graph: &mut Graph,
    output: &Output<'tcx>,
) {
    emit_leaf(fx, ty, result, None, graph, output);
}

fn emit_leaf<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    ty: Ty<'tcx>,
    result: ScalarValue,
    update: Option<ScalarValue>,
    graph: &mut Graph,
    output: &Output<'tcx>,
) {
    let tcx = fx.tcx;
    let keep_primal = output.keep_primal;
    let mut derivatives = Vec::new();
    if let Some(seed) = output.seed {
        if let Some((place, _, shadow_seed)) = output.memory {
            if let Some(ScalarValue(_, Some(index))) = update {
                graph.0[index].derivative = Some(Differential::seed(shadow_seed));
            }
            place.write_cvalue(fx, CValue::by_val(update.unwrap_or(result).0, place.layout()));
        }
        graph.reverse(fx, result, seed);
        let indirect_shadows = graph.1.iter().map(|input| {
            let layout = fx.layout_of(Ty::new_float(tcx, input.format));
            let shadow = CPlace::for_ptr(Pointer::new(input.shadows[0]), layout);
            (Some(input.node), shadow)
        }).collect::<Vec<_>>();
        for (node, shadow) in output.shadows.iter().map(|(input, slot)| (input.1, *slot)).chain(indirect_shadows) {
            let delta = node.and_then(|i| graph.0[i].derivative);
            if output.memory.is_some_and(|(_, original, _)| node == original.1) {
                // The old output shadow was consumed as a seed. Replace it
                // with the adjoint of the destination's original contents.
                let value = delta.map(|d| d.value(fx)).unwrap_or_else(|| {
                    let bits = if ty == tcx.types.f32 { types::I32 } else { types::I64 };
                    let zero = fx.bcx.ins().iconst(bits, 0);
                    codegen_bitcast(fx, if ty == tcx.types.f32 { types::F32 } else { types::F64 }, zero)
                });
                shadow.write_cvalue(fx, CValue::by_val(value, shadow.layout()));
            } else if let Some(delta) = delta {
                delta.add_to_shadow(fx, shadow);
            }
        }
        for input in &output.gradients {
            derivatives.push(input.1.and_then(|i| graph.0[i].derivative));
        }
    } else {
        if let Some(value) = update {
            let primal = output.forward_memory[0];
            primal.write_cvalue(fx, CValue::by_val(value.0, primal.layout()));
        }
        for (i, lane) in output.directions.iter().enumerate() {
            graph.forward(fx, lane, i);
            // Both outputs use the same propagation for this direction.
            if let Some(value) = update {
                let slot = output.forward_memory[i + 1];
                let tangent = value.1.and_then(|n| graph.0[n].derivative)
                    .map(|d| d.value(fx)).unwrap_or_else(|| {
                        let bits = if ty == tcx.types.f32 { types::I32 } else { types::I64 };
                        let zero = fx.bcx.ins().iconst(bits, 0);
                        codegen_bitcast(fx, if ty == tcx.types.f32 { types::F32 } else { types::F64 }, zero)
                    });
                slot.write_cvalue(fx, CValue::by_val(tangent, slot.layout()));
            }
            derivatives.push(result.1.and_then(|i| graph.0[i].derivative));
        }
    }
    let outputs = derivatives.len() + usize::from(keep_primal);
    let mut values = Vec::with_capacity(outputs);
    if keep_primal {
        values.push(result.0);
    }
    for (i, derivative) in derivatives.into_iter().enumerate() {
        values.push(derivative.map(|d| d.value(fx)).unwrap_or_else(|| {
            let single = if output.seed.is_some() {
                fx.bcx.func.dfg.value_type(output.gradients[i].0) == types::F32
            } else { ty == tcx.types.f32 };
            let bits = if single { types::I32 } else { types::I64 };
            let zero = fx.bcx.ins().iconst(bits, 0);
            codegen_bitcast(fx, if single { types::F32 } else { types::F64 }, zero)
        }));
    }
    if update.is_some() {
        write_return(fx, output, values);
    } else {
        write_result(fx, output, values);
    }
}

fn write_result<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, output: &Output<'tcx>, values: Vec<Value>,
) {
    if !output.forward_memory.is_empty() {
        assert_eq!(output.forward_memory.len(), values.len());
        for (&slot, value) in output.forward_memory.iter().zip(values) {
            slot.write_cvalue(fx, CValue::by_val(value, slot.layout()));
        }
        return;
    }
    write_return(fx, output, values);
}

fn write_return<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, output: &Output<'tcx>, values: Vec<Value>,
) {
    let ret = output.ret;
    if values.len() == 1 {
        ret.write_cvalue(fx, CValue::by_val(values[0], ret.layout()));
    } else {
        for (i, value) in values.into_iter().enumerate() {
            let field = if output.directions.len() > 1 {
                let index = fx.bcx.ins().iconst(types::I64, i as i64);
                ret.place_index(fx, index)
            } else {
                ret.place_field(fx, FieldIdx::from_usize(i))
            };
            field.write_cvalue(fx, CValue::by_val(value, field.layout()));
        }
    }
}
