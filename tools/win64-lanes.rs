// LLVM scalarizes narrow, non-power-of-two integer vectors for the
// Windows x64 ABI. Float vectors and vectors promoted to 128 bits are
// still single vector arguments. Count actual lanes, not layout padding.
fn win64_lanes<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
) -> Option<usize> {
    if tcx.sess.target.arch != Arch::X86_64
        || !tcx.sess.target.is_like_windows
        || tcx.sess.target.pointer_width != 64
        || !matches!(arg.mode, PassMode::Direct(_))
        || arg.layout.size.bytes() > 8
    {
        return None;
    }
    let BackendRepr::SimdVector { count, element } = arg.layout.backend_repr else {
        return None;
    };
    let n = count.as_u32();
    (!n.is_power_of_two() && scalar_to_clif_type(tcx, element).is_int()).then_some(n as usize)
}

// Keep the low lane bits. LLVM leaves the upper bits of argument registers
// unspecified, including when the lane occupies a stack argument slot.
fn win64_split<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    arg: CValue<'tcx>,
    count: usize,
) -> SmallVec<[Value; 2]> {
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

fn win64_pack<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    layout: TyAndLayout<'tcx>,
    lanes: &[Value],
) -> CValue<'tcx> {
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
