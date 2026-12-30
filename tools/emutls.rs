// The libgcc emutls ABI on x86-64 and AArch64 GNU/Linux uses a four-word
// control object. Its third word belongs to the runtime and must stay writable.
pub(crate) fn rustle_emutls(tcx: TyCtxt<'_>) -> bool {
    tcx.sess.tls_model() == rustc_target::spec::TlsModel::Emulated
        && matches!(
            tcx.sess.opts.target_triple.to_string().as_str(),
            "x86_64-unknown-linux-gnu" | "aarch64-unknown-linux-gnu"
        )
}

fn rustle_tls_address(
    fx: &mut FunctionCx<'_, '_, '_>,
    id: cranelift_codegen::ir::GlobalValue,
) -> cranelift_codegen::ir::Value {
    if !rustle_emutls(fx.tcx) {
        return fx.bcx.ins().tls_value(fx.pointer_type, id);
    }
    let descriptor = fx.bcx.ins().symbol_value(fx.pointer_type, id);
    let ptr = cranelift_codegen::ir::AbiParam::new(fx.pointer_type);
    fx.lib_call("__emutls_get_address", vec![ptr], vec![ptr], &[descriptor])[0]
}

fn rustle_define_emutls(
    module: &mut dyn Module,
    id: DataId,
    initial: &DataDescription,
    size: u64,
    align: u64,
) {
    let mut descriptor = DataDescription::new();
    descriptor.set_align(8);
    descriptor.set_used(initial.used);
    let mut bytes = vec![0_u8; 32];
    bytes[..8].copy_from_slice(&size.to_le_bytes());
    bytes[8..16].copy_from_slice(&align.to_le_bytes());
    descriptor.define(bytes.into_boxed_slice());
    if initial.custom_section.is_some()
        || (size != 0 && !matches!(&initial.init, cranelift_module::Init::Zeros { .. }))
    {
        // Use the original data description so relocations in the template
        // (such as pointers into read-only data) survive unchanged.
        let template = module.declare_anonymous_data(false, false).unwrap();
        module.define_data(template, initial).unwrap();
        let addr = module.declare_data_in_data(template, &mut descriptor);
        descriptor.write_data_addr(24, addr, 0);
    }
    module.define_data(id, &descriptor).unwrap();
}
