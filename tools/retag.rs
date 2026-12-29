// Retag plan construction is appended from rustc_codegen_ssa by retag.py.
use crate::prelude::*;
use rustc_abi::{FieldsShape, Variants};
use rustc_ast::Mutability;
use rustc_codegen_ssa::{RetagFlags, RetagInfo};
use rustc_data_structures::fx::FxIndexMap;
use rustc_data_structures::range_set::RangeSet;
use rustc_middle::mir::interpret::Allocation;
use rustc_middle::ty::layout::HasTypingEnv;

pub(crate) fn arguments(fx: &mut FunctionCx<'_, '_, '_>, fixed: usize) {
    if fx.tcx.sess.opts.unstable_opts.codegen_emit_retag.is_none() {
        return;
    }
    for local in fx.mir.args_iter().take(fixed) {
        let arg = fx.get_local_place(local);
        // SSA's UnsizedPlace stores a *mut T and retags that raw pointer
        // (no hook). CLIF holds its data and metadata directly. Do not
        // recurse into the dynamically sized pointee or its elements.
        if arg.layout().is_sized() {
            place(fx, arg, true);
        }
    }
}

pub(crate) struct ResultEdge {
    dest: BasicBlock,
    original: Block,
    plan: RetagPlan<Value>,
}

pub(crate) fn result_edge<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    dest: BasicBlock,
    place: CPlace<'tcx>,
) -> Option<ResultEdge> {
    fx.tcx.sess.opts.unstable_opts.codegen_emit_retag.as_ref()?;
    let plan = RetagPlan::build(fx, place.layout(), false)?;
    let original = std::mem::replace(&mut fx.block_map[dest], fx.bcx.create_block());
    Some(ResultEdge { dest, original, plan })
}

impl ResultEdge {
    pub(crate) fn finish<'tcx>(self, fx: &mut FunctionCx<'_, '_, 'tcx>, place: CPlace<'tcx>) {
        let edge = std::mem::replace(&mut fx.block_map[self.dest], self.original);
        fx.bcx.switch_to_block(edge);
        apply(fx, place, &self.plan);
        fx.bcx.ins().jump(self.original, &[]);
    }
}

pub(crate) fn reference<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    value: CValue<'tcx>,
) -> CValue<'tcx> {
    if fx.tcx.sess.opts.unstable_opts.codegen_emit_retag.is_none() {
        return value;
    }
    match RetagPlan::build(fx, value.layout(), false) {
        None => value,
        Some(RetagPlan::EmitRetag(info)) => register(fx, value, &info),
        Some(_) => fx
            .tcx
            .dcx()
            .span_fatal(fx.mir.span, "unexpected reference retag plan"),
    }
}

pub(crate) fn place<'tcx>(fx: &mut FunctionCx<'_, '_, 'tcx>, place: CPlace<'tcx>, entry: bool) {
    if !place.layout().is_sized() {
        fx.tcx
            .dcx()
            .span_fatal(fx.mir.span, "retagging an unsized place is unsupported");
    }
    if let Some(plan) = RetagPlan::build(fx, place.layout(), entry) {
        apply(fx, place, &plan);
    }
}

// The memory hook takes the address of the slot and returns nothing.
// A register hook returns the retagged pointer, preserving the metadata
// of a wide reference. The runtime supplies both non-unwinding C symbols.
fn hook(
    fx: &mut FunctionCx<'_, '_, '_>,
    address: Value,
    info: &RetagInfo<Value>,
    memory: bool,
) -> Option<Value> {
    let ptr = fx.pointer_type;
    let size = fx.bcx.ins().iconst(ptr, info.size.bytes() as i64);
    let flags = fx.bcx.ins().iconst(types::I8, i64::from(info.flags.bits()));
    let name = if memory {
        "__rust_retag_mem"
    } else {
        "__rust_retag_reg"
    };
    let params = [ptr, ptr, types::I8, ptr, ptr].map(AbiParam::new).to_vec();
    let returns = if memory {
        vec![]
    } else {
        vec![AbiParam::new(ptr)]
    };
    let args = [address, size, flags, info.im_layout, info.pin_layout];
    fx.lib_call(name, params, returns, &args).first().copied()
}

fn register<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    value: CValue<'tcx>,
    info: &RetagInfo<Value>,
) -> CValue<'tcx> {
    let layout = value.layout();
    if matches!(layout.backend_repr, BackendRepr::ScalarPair { .. }) {
        let (ptr, meta) = value.load_scalar_pair(fx);
        let ptr = hook(fx, ptr, info, false).unwrap();
        CValue::by_val_pair(ptr, meta, layout)
    } else {
        let ptr = value.load_scalar(fx);
        CValue::by_val(hook(fx, ptr, info, false).unwrap(), layout)
    }
}

fn apply<'tcx>(fx: &mut FunctionCx<'_, '_, 'tcx>, place: CPlace<'tcx>, plan: &RetagPlan<Value>) {
    let layout = place.layout();
    let RetagPlan::Recurse {
        field_plans,
        variant_plans,
    } = plan
    else {
        let RetagPlan::EmitRetag(info) = plan else {
            unreachable!()
        };
        if let Some(slot) = place.try_to_ptr() {
            let addr = slot.get_addr(fx);
            hook(fx, addr, info, true);
        } else {
            let value = place.to_cvalue(fx);
            let result = register(fx, value, info);
            place.write_cvalue(fx, result);
        }
        return;
    };
    match field_plans {
        Some(RetagFields::Arbitrary(fields)) => {
            for (&ix, field) in fields {
                let inner = place.place_field(fx, ix);
                apply(fx, inner, field);
            }
        }
        Some(RetagFields::Array(element)) => {
            let FieldsShape::Array { count, .. } = layout.fields else {
                unreachable!()
            };
            let body = fx.bcx.create_block();
            let exit = fx.bcx.create_block();
            let index = fx.bcx.append_block_param(body, fx.pointer_type);
            let zero = fx.bcx.ins().iconst(fx.pointer_type, 0);
            fx.bcx.ins().jump(body, &[zero.into()]);
            fx.bcx.switch_to_block(body);
            let item = place.place_index(fx, index);
            apply(fx, item, element);
            let next = fx.bcx.ins().iadd_imm_u(index, 1);
            let end = fx.bcx.ins().icmp_imm_u(IntCC::Equal, next, count as i64);
            fx.bcx.ins().brif(end, exit, &[], body, &[next.into()]);
            fx.bcx.switch_to_block(exit);
        }
        None => {}
    }
    if !variant_plans.is_empty() {
        let ty = layout.ty.discriminant_ty(fx.tcx);
        let tag_layout = fx.layout_of(ty);
        let dest = CPlace::new_stack_slot(fx, tag_layout);
        let value = place.to_cvalue(fx);
        crate::discriminant::codegen_get_discriminant(fx, dest, value, tag_layout);
        let discr = dest.to_cvalue(fx).load_scalar(fx);
        let join = fx.bcx.create_block();
        let mut switch = cranelift_frontend::Switch::new();
        let mut blocks = Vec::new();
        for (&ix, variant) in variant_plans {
            let Some(tag) = layout.ty.discriminant_for_variant(fx.tcx, ix) else {
                fx.tcx
                    .dcx()
                    .span_fatal(fx.mir.span, "missing discriminant for retag plan");
            };
            let block = fx.bcx.create_block();
            switch.set_entry(tag_layout.size.truncate(tag.val), block);
            blocks.push((block, ix, variant));
        }
        crate::base::rustle_switch(fx, switch, discr, join);
        for (block, ix, variant) in blocks {
            fx.bcx.switch_to_block(block);
            let inner = place.downcast_variant(fx, ix);
            apply(fx, inner, variant);
            fx.bcx.ins().jump(join, &[]);
        }
        fx.bcx.switch_to_block(join);
    }
}
