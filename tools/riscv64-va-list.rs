// Count after ABI lowering, including hidden return pointers and stack pads.
// Fixed FP overflow and all unnamed floats have already become integer words.
fn rustle_rv64_words(tcx: TyCtxt<'_>, sig: &Signature) -> usize {
    sig.params.iter().map(|p| match p.value_type {
        types::F16 | types::F32 | types::F64 => 0,
        types::I128 | types::F128 => 2,
        t if t.is_int() && !matches!(p.purpose, ArgumentPurpose::StructArgument(_)) => 1,
        _ => tcx.dcx().fatal("unsupported RV64 variadic fixed argument"),
    }).sum()
}

// The psABI requires a contiguous save area immediately below the caller's
// stack arguments. A regular Cranelift prologue would put its frame record
// there. Save the unused argument registers before entering the CLIF body.
pub(crate) fn rustle_rv64_entry(
    tcx: TyCtxt<'_>,
    module: &mut dyn cranelift_module::Module,
    public: cranelift_module::FuncId,
    sig: &Signature,
) -> cranelift_module::FuncId {
    let gp = rustle_rv64_words(tcx, sig);
    if gp >= 8 {
        return public;
    }
    let body = module.declare_anonymous_function(sig).unwrap();
    let mut words = vec![
        0xfb010113u32, // addi sp,sp,-80
        0x00113423,    // sd ra,8(sp)
    ];
    for i in gp as u32..8 {
        let offset = 16 + 8 * i;
        // sd a[i],offset(sp)
        words.push(((offset >> 5) << 25) | ((10 + i) << 20) | ((offset & 31) << 7) | 0x13023);
    }
    let call = cranelift_module::ModuleReloc {
        offset: (words.len() * 4) as u32,
        kind: cranelift_codegen::binemit::Reloc::RiscvCallPlt,
        name: body.into(),
        addend: 0,
    };
    words.extend([
        0x00000097, // auipc ra,0
        0x000080e7, // jalr ra,ra,0
        0x00813083, // ld ra,8(sp)
        0x05010113, // addi sp,sp,80
        0x00008067, // ret
    ]);
    let bytes: Vec<u8> = words.into_iter().flat_map(u32::to_le_bytes).collect();
    module.define_function_bytes(public, 4, &bytes, &[call]).unwrap();
    body
}
