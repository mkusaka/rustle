// Keep instrumentation opt-in and tracked by the compiler's cfg hash.
// A normal CLIF call preserves live arguments and return values.
pub(crate) fn native_trace(fx: &mut FunctionCx<'_, '_, '_>, event: i64) {
    let sess = fx.tcx.sess;
    if !sess
        .config
        .contains(&(rustc_span::Symbol::intern("rustle_native_trace"), None))
        || matches!(
            fx.tcx.codegen_instance_attrs(fx.instance.def).instrument_fn,
            Some(rustc_attr_ir::InstrumentFnAttr::Off)
        )
    {
        return;
    }
    let target = sess.opts.target_triple.to_string();
    if target != "x86_64-unknown-linux-gnu"
        && !crate::rustle_linux_arm64(&target)
        && !crate::rustle_linux_rv64(&target)
    {
        sess.dcx().fatal(
            "Rustle native traces require x86-64 GNU/Linux or AArch64 or RV64 Linux with GNU or musl",
        );
    }
    let mut data = cranelift_module::DataDescription::new();
    data.define(fx.symbol_name.as_bytes().into());
    let id = fx.module.declare_anonymous_data(false, false).unwrap();
    fx.module.define_data(id, &data).unwrap();
    let global = fx.module.declare_data_in_func(id, fx.bcx.func);
    let ptr = fx.bcx.ins().symbol_value(fx.pointer_type, global);
    let len = fx.bcx.ins().iconst(types::I64, fx.symbol_name.len() as i64);
    let kind = fx.bcx.ins().iconst(types::I64, event);
    let _ = fx.lib_call(
        "__rustle_trace_v1",
        vec![AbiParam::new(types::I64); 3],
        vec![],
        &[ptr, len, kind],
    );
}
