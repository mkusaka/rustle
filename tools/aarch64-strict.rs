// A packed field can be naturally aligned at runtime, even at a nonzero
// offset. Keep a single native transfer on that path. Otherwise move bytes
// through a naturally aligned temporary so no access crosses a field edge.
impl Pointer {
    pub(crate) fn rustle_strict_scalar(fx: &FunctionCx<'_, '_, '_>, ty: Type, flags: MemFlagsData) -> bool {
        (ty.is_int() || ty.is_float()) && ty.bytes() > 1 && !flags.aligned()
            && fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
            && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
            && fx.tcx.sess.target.features.split(',')
                .chain(fx.tcx.sess.opts.cg.target_feature.split(','))
                .rev()
                .find_map(|feature| match feature {
                    "+strict-align" => Some(true),
                    "-strict-align" => Some(false),
                    _ => None,
                })
                .unwrap_or(false)
    }

    fn rustle_scalar_transfer(
        self,
        fx: &mut FunctionCx<'_, '_, '_>,
        ty: Type,
        flags: MemFlagsData,
        store: Option<Value>,
    ) -> Option<Value> {
        let addr = self.get_addr(fx);
        let size = ty.bytes();
        let aligned = fx.bcx.create_block();
        let packed = fx.bcx.create_block();
        let done = fx.bcx.create_block();
        let result = store.is_none().then(|| fx.bcx.append_block_param(done, ty));
        let mask = fx.bcx.ins().iconst(fx.pointer_type, i64::from(size - 1));
        let offset = fx.bcx.ins().band(addr, mask);
        fx.bcx.ins().brif(offset, packed, &[], aligned, &[]);

        fx.bcx.switch_to_block(aligned);
        if let Some(value) = store {
            fx.bcx.ins().store(flags.with_aligned(), value, addr, 0);
            fx.bcx.ins().jump(done, &[]);
        } else {
            let value = fx.bcx.ins().load(ty, flags.with_aligned(), addr, 0);
            fx.bcx.ins().jump(done, &[value.into()]);
        }

        fx.bcx.switch_to_block(packed);
        let slot = fx.create_stack_slot(size, size);
        let temp = slot.get_addr(fx);
        let trusted = MemFlagsData::trusted();
        if let Some(value) = store {
            fx.bcx.ins().store(trusted, value, temp, 0);
            for i in 0..size as i32 {
                let byte = fx.bcx.ins().load(types::I8, trusted, temp, i);
                fx.bcx.ins().store(flags, byte, addr, i);
            }
            fx.bcx.ins().jump(done, &[]);
        } else {
            for i in 0..size as i32 {
                let byte = fx.bcx.ins().load(types::I8, flags, addr, i);
                fx.bcx.ins().store(trusted, byte, temp, i);
            }
            let value = fx.bcx.ins().load(ty, trusted, temp, 0);
            fx.bcx.ins().jump(done, &[value.into()]);
        }
        fx.bcx.switch_to_block(done);
        result
    }
}
