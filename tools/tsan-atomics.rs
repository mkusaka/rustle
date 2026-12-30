// The TSan ABI performs the operation itself. Calling a range hook before
// a CLIF atomic would lose the synchronization semantics of the access.
fn rustle_tsan_atomic<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    name: Symbol,
    instance: Instance<'tcx>,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
) {
    use rustc_middle::ty::consts::AtomicOrdering::*;
    let generics = instance.args;
    // compiler-rt follows the C memory_order numbering, including the
    // consume slot absent from Rust's ordering enum.
    let order = |index| match generics.const_at(index).to_value().to_branch()[0]
        .to_leaf()
        .to_atomic_ordering()
    {
        Relaxed => 0,
        Acquire => 2,
        Release => 3,
        AcqRel => 4,
        SeqCst => 5,
    };
    if matches!(name, sym::atomic_fence | sym::atomic_singlethreadfence) {
        let symbol = if name == sym::atomic_fence {
            "__tsan_atomic_thread_fence"
        } else {
            "__tsan_atomic_signal_fence"
        };
        let ord = fx.bcx.ins().iconst(types::I32, order(0));
        let _ = fx.lib_call(symbol, vec![AbiParam::new(types::I32)], vec![], &[ord]);
        return;
    }
    let (op, order_index) = match name {
        sym::atomic_load => ("load", 1),
        sym::atomic_store => ("store", 1),
        sym::atomic_xchg => ("exchange", 1),
        sym::atomic_min
        | sym::atomic_max
        | sym::atomic_umin
        | sym::atomic_umax
        | sym::atomic_cxchg
        | sym::atomic_cxchgweak => ("compare_exchange_val", 1),
        sym::atomic_xadd => ("fetch_add", 2),
        sym::atomic_xsub => ("fetch_sub", 2),
        sym::atomic_and => ("fetch_and", 2),
        sym::atomic_or => ("fetch_or", 2),
        sym::atomic_xor => ("fetch_xor", 2),
        sym::atomic_nand => ("fetch_nand", 2),
        _ => fx
            .tcx
            .dcx()
            .fatal("Unsupported Rustle ThreadSanitizer atomic operation"),
    };
    let rust_ty = generics.type_at(0);
    let ty = fx
        .clif_type(rust_ty)
        .filter(|t| t.is_int() && t.bits() <= 128)
        .unwrap_or_else(|| {
            fx.tcx
                .dcx()
                .fatal("Expected an 8 to 128 bit ThreadSanitizer atomic")
        });
    if !matches!(rust_ty.kind(), ty::Int(_) | ty::Uint(_) | ty::RawPtr(..))
        || (order_index == 2
            && generics.type_at(1) != rust_ty
            && !(rust_ty.is_raw_ptr() && generics.type_at(1) == fx.tcx.types.usize))
    {
        fx.tcx
            .dcx()
            .fatal("Expected integer or pointer ThreadSanitizer atomic operands");
    }
    let mut values: Vec<_> = args
        .iter()
        .map(|a| codegen_operand(fx, &a.node).load_scalar(fx))
        .collect();
    if matches!(
        name,
        sym::atomic_min | sym::atomic_max | sym::atomic_umin | sym::atomic_umax
    ) {
        // The TSan runtime lacks min/max. Even when the operand loses,
        // complete an RMW so a release sequence is preserved.
        let cmp = match name {
            sym::atomic_min => IntCC::SignedLessThan,
            sym::atomic_max => IntCC::SignedGreaterThan,
            sym::atomic_umin => IntCC::UnsignedLessThan,
            _ => IntCC::UnsignedGreaterThan,
        };
        let retry = fx.bcx.create_block();
        let done = fx.bcx.create_block();
        let old = fx.bcx.append_block_param(retry, ty);
        let zero = if ty == types::I128 {
            let half = fx.bcx.ins().iconst(types::I64, 0);
            fx.bcx.ins().iconcat(half, half)
        } else {
            fx.bcx.ins().iconst(ty, 0)
        };
        fx.bcx.ins().jump(retry, &[zero.into()]);
        fx.bcx.switch_to_block(retry);
        let keep = fx.bcx.ins().icmp(cmp, old, values[1]);
        let new = fx.bcx.ins().select(keep, old, values[1]);
        let success = fx.bcx.ins().iconst(types::I32, order(1));
        let relaxed = fx.bcx.ins().iconst(types::I32, 0);
        let args = [values[0], old, new, success, relaxed];
        let params = args
            .iter()
            .map(|&v| crate::abi::lib_call_arg_param(fx.tcx, fx.bcx.func.dfg.value_type(v), false))
            .collect();
        let symbol = format!("__tsan_atomic{}_compare_exchange_val", ty.bits());
        let seen = fx.lib_call(&symbol, params, vec![AbiParam::new(ty)], &args)[0];
        let won = fx.bcx.ins().icmp(IntCC::Equal, old, seen);
        fx.bcx.ins().brif(won, done, &[], retry, &[seen.into()]);
        fx.bcx.seal_block(retry);
        fx.bcx.seal_block(done);
        fx.bcx.switch_to_block(done);
        ret.write_cvalue(fx, CValue::by_val(old, ret.layout()));
        return;
    }
    let cas = matches!(name, sym::atomic_cxchg | sym::atomic_cxchgweak);
    values.push(fx.bcx.ins().iconst(types::I32, order(order_index)));
    if cas {
        values.push(fx.bcx.ins().iconst(types::I32, order(2)));
    }
    let params = values
        .iter()
        .map(|&v| crate::abi::lib_call_arg_param(fx.tcx, fx.bcx.func.dfg.value_type(v), false))
        .collect();
    let symbol = format!("__tsan_atomic{}_{}", ty.bits(), op);
    if name == sym::atomic_store {
        let _ = fx.lib_call(&symbol, params, vec![], &values);
        return;
    }
    let result = fx.lib_call(&symbol, params, vec![AbiParam::new(ty)], &values)[0];
    let out = if cas {
        // Rust permits a weak CAS to succeed whenever a strong CAS would.
        let equal = fx.bcx.ins().icmp(IntCC::Equal, result, values[1]);
        CValue::by_val_pair(result, equal, ret.layout())
    } else {
        CValue::by_val(result, ret.layout())
    };
    ret.write_cvalue(fx, out);
}
