
fn rustle_wide_elf(fx: &FunctionCx<'_, '_, '_>) -> bool {
    use rustc_target::spec::{Arch, BinaryFormat};
    let target = &fx.tcx.sess.target;
    matches!(target.arch, Arch::X86_64 | Arch::AArch64 | Arch::RiscV64)
        && target.binary_format == BinaryFormat::Elf
        && target.endian == rustc_abi::Endian::Little
        && target.pointer_width == 64
}

// Rustle represents a 128-bit literal as two immediate 64-bit words.
// Never assume a load, a block parameter or a computed divisor is constant.
fn rustle_div_power(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: BinOp,
    signed: bool,
    [x, divisor]: [Value; 2],
) -> Option<Value> {
    use cranelift_codegen::ir::{InstructionData, Opcode, ValueDef};
    let dfg = &fx.bcx.func.dfg;
    let ValueDef::Result(inst, 0) = dfg.value_def(divisor) else { return None };
    let InstructionData::Binary { opcode: Opcode::Iconcat, args: [lo, hi] } =
        dfg.insts[inst] else { return None };
    let word = |v| {
        let ValueDef::Result(inst, 0) = dfg.value_def(v) else { return None };
        let InstructionData::UnaryImm { opcode: Opcode::Iconst, imm } =
            dfg.insts[inst] else { return None };
        Some(u128::from(imm.bits() as u64))
    };
    let bits = word(lo)? | (word(hi)? << 64);
    let negative = signed && (bits as i128) < 0;
    let magnitude = if negative { bits.wrapping_neg() } else { bits };
    if !magnitude.is_power_of_two() || (negative && magnitude == 1) {
        return None;
    }
    if !rustle_wide_elf(fx) {
        return None;
    }

    let shift = i64::from(magnitude.trailing_zeros());
    let mask = magnitude - 1;
    let lo = fx.bcx.ins().iconst(types::I64, mask as i64);
    let hi = fx.bcx.ins().iconst(types::I64, (mask >> 64) as i64);
    let mask = fx.bcx.ins().iconcat(lo, hi);
    let rem = matches!(op, BinOp::Rem);
    if !signed {
        return Some(if rem {
            fx.bcx.ins().band(x, mask)
        } else {
            fx.bcx.ins().ushr_imm_u(x, shift)
        });
    }
    // An arithmetic shift rounds down. Bias negative dividends by
    // |divisor| - 1 first so the quotient rounds toward zero.
    let (_, top) = fx.bcx.ins().isplit(x);
    let sign = fx.bcx.ins().sshr_imm_u(top, 63);
    let sign = fx.bcx.ins().iconcat(sign, sign);
    let bias = fx.bcx.ins().band(sign, mask);
    let adjusted = fx.bcx.ins().iadd(x, bias);
    Some(if rem {
        // The remainder has the sign of the dividend for either divisor sign.
        let low = fx.bcx.ins().band(adjusted, mask);
        fx.bcx.ins().isub(low, bias)
    } else {
        let quotient = fx.bcx.ins().sshr_imm_u(adjusted, shift);
        if negative { fx.bcx.ins().ineg(quotient) } else { quotient }
    })
}
