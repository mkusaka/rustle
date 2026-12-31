// A packed field can be naturally aligned at runtime, even at a nonzero
// offset. Keep a single native transfer on that path. Otherwise move bytes
// through a naturally aligned temporary so no access crosses a field edge.
impl Pointer {
    pub(crate) fn rustle_strict_scalar(fx: &FunctionCx<'_, '_, '_>, ty: Type, flags: MemFlagsData) -> bool {
        if !(ty.is_int() || ty.is_float()) || ty.bytes() <= 1 || flags.aligned() {
            return false;
        }
        // Baseline RV64 permits environments that trap on an unaligned
        // scalar transfer. Only opt out with an explicit CPU capability.
        if fx.tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64 {
            return !fx.tcx.sess.internal_target_features
                .contains(&rustc_span::Symbol::intern("unaligned-scalar-mem"));
        }
        fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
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

    // A packed field's type alignment may exceed its actual alignment.
    // Check both pointers once for the entire small aggregate. Read all
    // chunks before writing, including when the source and destination alias.
    pub(crate) fn rustle_strict_copy(
        fx: &mut FunctionCx<'_, '_, '_>,
        src: Value,
        dst: Value,
        size: u64,
        flags: MemFlagsData,
    ) {
        let copy = |fx: &mut FunctionCx<'_, '_, '_>, ty: Type| {
            let mut values = smallvec::SmallVec::<[(Value, i32); 32]>::new();
            for offset in (0..size as i32).step_by(ty.bytes() as usize) {
                values.push((fx.bcx.ins().load(ty, flags, src, offset), offset));
            }
            for (value, offset) in values {
                fx.bcx.ins().store(flags, value, dst, offset);
            }
        };
        let ty = match size.trailing_zeros() {
            0 => return copy(fx, types::I8),
            1 => types::I16,
            2 => types::I32,
            _ => types::I64,
        };
        let aligned = fx.bcx.create_block();
        let packed = fx.bcx.create_block();
        let done = fx.bcx.create_block();
        let either = fx.bcx.ins().bor(src, dst);
        let mask = fx.bcx.ins().iconst(fx.pointer_type, i64::from(ty.bytes() - 1));
        let offset = fx.bcx.ins().band(either, mask);
        fx.bcx.ins().brif(offset, packed, &[], aligned, &[]);
        fx.bcx.switch_to_block(aligned);
        copy(fx, ty);
        fx.bcx.ins().jump(done, &[]);
        fx.bcx.switch_to_block(packed);
        copy(fx, types::I8);
        fx.bcx.ins().jump(done, &[]);
        fx.bcx.switch_to_block(done);
    }
}
