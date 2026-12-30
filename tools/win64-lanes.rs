// Number of integer ABI components for scalarized x86-64 vectors.
// Odd, narrow vectors use one slot per logical lane. A single i128 lane
// uses two 64-bit slots. Other vectors follow the ordinary ABI path.
fn x64_lanes<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
) -> Option<usize> {
    if tcx.sess.target.arch != Arch::X86_64
        || tcx.sess.target.pointer_width != 64
        || !matches!(arg.mode, PassMode::Direct(_))
        || arg.layout.size.bytes() > 16
    {
        return None;
    }
    let BackendRepr::SimdVector { count, element } = arg.layout.backend_repr else {
        return None;
    };
    let n = count.as_u32();
    let ty = scalar_to_clif_type(tcx, element);
    // LLVM splits a one-lane i128 vector into two independent words.
    // Unlike a scalar i128, these may straddle the final GPR and the stack.
    if n == 1 && ty == types::I128 {
        return Some(2);
    }
    (arg.layout.size.bytes() <= 8 && !n.is_power_of_two() && ty.is_int()).then_some(n as usize)
}

fn x64_lane_param(count: usize) -> AbiParam {
    AbiParam::new(if count == 2 { types::I64 } else { types::I32 })
}

// Keep the low lane bits. LLVM leaves the upper bits of argument registers
// unspecified, including when the lane occupies a stack argument slot.
fn x64_split<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    arg: CValue<'tcx>,
    count: usize,
) -> SmallVec<[Value; 2]> {
    if count == 2 {
        let value = arg.load_scalar(fx);
        let (lo, hi) = fx.bcx.ins().isplit(value);
        return smallvec![lo, hi];
    }
    let ty = crate::intrinsics::clif_vector_type(fx.tcx, arg.layout()).lane_type();
    let src = arg.force_stack(fx).0;
    (0..count)
        .map(|i| {
            let offset = i as i64 * i64::from(ty.bytes());
            let lane = src.offset_i64(fx, offset).load(fx, ty, MemFlagsData::trusted());
            fx.bcx.ins().uextend(types::I32, lane)
        })
        .collect()
}

fn x64_pack<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    layout: TyAndLayout<'tcx>,
    lanes: &[Value],
) -> CValue<'tcx> {
    if let [lo, hi] = *lanes {
        return CValue::by_val(fx.bcx.ins().iconcat(lo, hi), layout);
    }
    let ty = crate::intrinsics::clif_vector_type(fx.tcx, layout).lane_type();
    let slot = fx.create_stack_slot(8, 8);
    let zero = fx.bcx.ins().iconst(types::I64, 0);
    slot.store(fx, zero, MemFlagsData::trusted());
    for (i, &lane) in lanes.iter().enumerate() {
        let offset = i as i64 * i64::from(ty.bytes());
        let lane = fx.bcx.ins().ireduce(ty, lane);
        slot.offset_i64(fx, offset).store(fx, lane, MemFlagsData::trusted());
    }
    CValue::by_ref(slot, layout)
}

// A one-lane binary128 SIMD value follows the floating-point result
// convention on Win64. Vectorcall still returns its value in XMM0.
fn win64_f128_sret<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> bool {
    tcx.sess.target.arch == Arch::X86_64
        && tcx.sess.target.pointer_width == 64
        && (abi.conv == CanonAbi::X86(X86Call::Win64)
            || (tcx.sess.target.is_like_windows && abi.conv == CanonAbi::C))
        && matches!(abi.ret.mode, PassMode::Direct(_))
        && matches!(abi.ret.layout.backend_repr, BackendRepr::SimdVector { element, count }
            if count.as_u32() == 1 && scalar_to_clif_type(tcx, element) == types::F128)
}

fn x64_abi_return<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
) -> (Option<AbiParam>, Vec<AbiParam>) {
    if win64_f128_sret(tcx, abi) {
        (Some(AbiParam::special(types::I64, ArgumentPurpose::StructReturn)), vec![])
    } else {
        abi.ret.get_abi_return(tcx)
    }
}
