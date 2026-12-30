// Unlike scalar i128, each vector lane uses two independent words,
// which can straddle the last GPR and the first stack slot.
fn integer_vector_words<'tcx>(
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
) -> Option<usize> {
    use rustc_abi::{Integer, Primitive};
    let BackendRepr::SimdVector { count, element } = arg.layout.backend_repr else {
        return None;
    };
    (matches!(arg.mode, PassMode::Direct(_))
        && matches!(element.primitive(), Primitive::Int(Integer::I128, _))
        && count.as_u32() <= 4)
        .then(|| 2 * count.as_u32() as usize)
}

fn binary128_lanes(layout: TyAndLayout<'_>) -> Option<usize> {
    use rustc_abi::{Float, Primitive};
    let BackendRepr::SimdVector { count, element } = layout.backend_repr else {
        return None;
    };
    (matches!(element.primitive(), Primitive::Float(Float::F128)) && count.as_u32() <= 4)
        .then(|| count.as_u32() as usize)
}

fn split_wide_vector<'tcx>(arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>) -> bool {
    integer_vector_words(arg).is_some_and(|words| words > 2)
        || (matches!(arg.mode, PassMode::Direct(_)) && binary128_lanes(arg.layout).is_some_and(|n| n > 1))
}

fn x64_lane_sret(layout: TyAndLayout<'_>, count: usize) -> bool {
    // Ordinary SysV has two XMM and three integer result registers.
    count > 3 || (count == 3 && binary128_lanes(layout).is_some())
}

// Number of scalar ABI components. Narrow odd vectors use one slot per
// logical lane. Ignore padding lanes for both widths.
fn x64_lanes<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
) -> Option<usize> {
    // AArch64 shares this scalar ABI only for a three-byte vector
    // padded to four bytes. LLVM passes and returns three independent
    // i32 slots. Packed vectors use a different layout.
    if tcx.sess.target.arch == Arch::AArch64
        && matches!(arg.mode, PassMode::Direct(_))
        && arg.layout.size.bytes() == 4
        && let BackendRepr::SimdVector { count, element } = arg.layout.backend_repr
        && count.as_u32() == 3
        && matches!(element.primitive(), rustc_abi::Primitive::Int(rustc_abi::Integer::I8, _))
        && crate::rustle_aarch64_fp_abi(tcx.sess)
    {
        return Some(3);
    }
    if tcx.sess.target.arch != Arch::X86_64
        || tcx.sess.target.pointer_width != 64
        || !matches!(arg.mode, PassMode::Direct(_))
    {
        if split_wide_vector(arg) {
            tcx.dcx().fatal("wide 128-bit SIMD lanes require x86-64");
        }
        return None;
    }
    if split_wide_vector(arg) || integer_vector_words(arg).is_some() {
        return integer_vector_words(arg).or_else(|| binary128_lanes(arg.layout));
    }
    let BackendRepr::SimdVector { count, element } = arg.layout.backend_repr else {
        return None;
    };
    let n = count.as_u32();
    let ty = scalar_to_clif_type(tcx, element);
    (arg.layout.size.bytes() <= 8 && !n.is_power_of_two() && ty.is_int()).then_some(n as usize)
}

fn x64_lane_param(layout: TyAndLayout<'_>) -> AbiParam {
    AbiParam::new(if binary128_lanes(layout).is_some() {
        types::F128
    } else if layout.size.bytes() >= 16 {
        types::I64
    } else {
        types::I32
    })
}

// Keep the low lane bits. LLVM leaves the upper bits of argument registers
// unspecified, including when the lane occupies a stack argument slot.
fn x64_split<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    arg: CValue<'tcx>,
    count: usize,
) -> SmallVec<[Value; 2]> {
    if count == 2 && arg.layout().size.bytes() == 16 {
        let value = arg.load_scalar(fx);
        let (lo, hi) = fx.bcx.ins().isplit(value);
        return smallvec![lo, hi];
    }
    let src = arg.force_stack(fx).0;
    if arg.layout().size.bytes() > 16 {
        let ty = x64_lane_param(arg.layout()).value_type;
        return (0..count)
            .map(|i| src.offset_i64(fx, i as i64 * i64::from(ty.bytes())).load(fx, ty, MemFlagsData::new()))
            .collect();
    }
    let ty = crate::intrinsics::clif_vector_type(fx.tcx, arg.layout()).lane_type();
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
    if layout.size.bytes() == 16 && let [lo, hi] = *lanes {
        return CValue::by_val(fx.bcx.ins().iconcat(lo, hi), layout);
    }
    if layout.size.bytes() > 16 {
        let slot = fx.create_stack_slot(layout.size.bytes() as u32, layout.align.bytes() as u32);
        let stride = i64::from(x64_lane_param(layout).value_type.bytes());
        for (i, &word) in lanes.iter().enumerate() {
            slot.offset_i64(fx, i as i64 * stride).store(fx, word, MemFlagsData::trusted());
        }
        return CValue::by_ref(slot, layout);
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

// Binary128 SIMD values follow the floating-point result
// convention on Win64. Vectorcall returns individual lanes in XMM registers.
fn win64_f128_sret<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> bool {
    tcx.sess.target.arch == Arch::X86_64
        && tcx.sess.target.pointer_width == 64
        && (abi.conv == CanonAbi::X86(X86Call::Win64)
            || (tcx.sess.target.is_like_windows && abi.conv == CanonAbi::C))
        && matches!(abi.ret.mode, PassMode::Direct(_))
        && binary128_lanes(abi.ret.layout).is_some()
}

fn x64_indirect_lanes<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> bool {
    win64_f128_sret(tcx, abi)
        || (x64_lanes(tcx, &abi.ret).is_some() && x64_abi_return(tcx, abi).0.is_some())
}

fn x64_abi_return<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
) -> (Option<AbiParam>, Vec<AbiParam>) {
    if abi.conv == CanonAbi::X86(X86Call::Vectorcall)
        && let Some(n) = binary128_lanes(abi.ret.layout)
        && n > 2
        && x64_lanes(tcx, &abi.ret).is_some()
    {
        // Vectorcall extends the binary128 sequence through XMM3.
        let mut lane = AbiParam::new(types::F128);
        lane.rustle_vectorcall = true;
        return (None, vec![lane; n]);
    }
    if win64_f128_sret(tcx, abi) {
        (Some(AbiParam::special(types::I64, ArgumentPurpose::StructReturn)), vec![])
    } else {
        abi.ret.get_abi_return(tcx)
    }
}
