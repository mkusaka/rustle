// This path is only for ordinary, nonvolatile byte fills of a known size.
// Neither the MIR repeat nor the pointee of write_bytes implies vector alignment.
pub(crate) fn rustle_small_fill(
    fx: &mut FunctionCx<'_, '_, '_>,
    addr: Value,
    byte: Value,
    bytes: u64,
) -> bool {
    use rustc_session::config::OptLevel;
    use rustc_target::spec::Arch;
    let target = &fx.tcx.sess.target;
    let supported = target.arch == Arch::X86_64
        || (target.arch == Arch::AArch64
            && fx.tcx.sess.internal_target_features.contains(&rustc_span::Symbol::intern("neon"))
            && !fx.tcx.sess.opts.cg.target_feature.split(',').any(|flag| flag == "+strict-align")
            && !target.features.contains("+strict-align"));
    if bytes > 64
        || !supported
        || fx.tcx.sess.target.os != rustc_target::spec::Os::Linux
        || fx.pointer_type != types::I64
        || !matches!(fx.tcx.sess.opts.optimize, OptLevel::More | OptLevel::Aggressive)
        || fx.tcx.sess.opts.cg.no_prepopulate_passes
    {
        if bytes <= 32 && crate::intrinsics::rustle_arm_memory_target(fx) {
            // No assumptions about SIMD availability or pointer alignment.
            for i in 0..bytes as i32 {
                fx.bcx.ins().store(MemFlagsData::new(), byte, addr, i);
            }
            return true;
        }
        return false;
    }

    rustle_inline_fill(fx, addr, byte, bytes);
    true
}

// The direct inline intrinsic requires stores even at opt-level=0.
pub(crate) fn rustle_inline_fill(
    fx: &mut FunctionCx<'_, '_, '_>,
    addr: Value,
    byte: Value,
    bytes: u64,
) {
    assert!(bytes <= 64);
    let mut remaining = bytes as i32;
    let mut offset = 0i32;
    if remaining >= 16 {
        let chunk = fx.bcx.ins().splat(types::I8X16, byte);
        while remaining >= 16 {
            fx.bcx.ins().store(MemFlagsData::new(), chunk, addr, offset);
            remaining -= 16;
            offset += 16;
        }
    }
    // Exact-width tail, including a no-op for a zero-byte fill.
    if remaining >= 2 {
        let value = fx.bcx.ins().uextend(types::I64, byte);
        let word = fx.bcx.ins().imul_imm_u(value, 0x0101_0101_0101_0101);
        for (width, ty) in [(8, types::I64), (4, types::I32), (2, types::I16)] {
            if remaining >= width {
                let part = if width == 8 {
                    word
                } else {
                    fx.bcx.ins().ireduce(ty, word)
                };
                fx.bcx.ins().store(MemFlagsData::new(), part, addr, offset);
                remaining -= width;
                offset += width;
            }
        }
    }
    if remaining == 1 {
        fx.bcx.ins().store(MemFlagsData::new(), byte, addr, offset);
    }
}
