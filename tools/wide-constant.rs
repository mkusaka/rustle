// CLIF's variable shift lowering on x64 masks the count and selects
// between the two halves at runtime, even for an immediate count.
fn rustle_wide_shift(
    fx: &mut FunctionCx<'_, '_, '_>,
    value: Value,
    count: i64,
    left: bool,
    signed: bool,
) -> Value {
    debug_assert!((0..128).contains(&count));
    if count == 0 {
        return value;
    }
    let (lo, hi) = fx.bcx.ins().isplit(value);
    let (lo, hi) = if left && count >= 64 {
        let high = fx.bcx.ins().ishl_imm_u(lo, count - 64);
        (fx.bcx.ins().iconst(types::I64, 0), high)
    } else if left {
        let upper = fx.bcx.ins().ishl_imm_u(hi, count);
        let carry = fx.bcx.ins().ushr_imm_u(lo, 64 - count);
        let low = fx.bcx.ins().ishl_imm_u(lo, count);
        (low, fx.bcx.ins().bor(upper, carry))
    } else {
        let top = if signed {
            fx.bcx.ins().sshr_imm_u(hi, count % 64)
        } else {
            fx.bcx.ins().ushr_imm_u(hi, count % 64)
        };
        if count >= 64 {
            let high = if signed {
                fx.bcx.ins().sshr_imm_u(hi, 63)
            } else {
                fx.bcx.ins().iconst(types::I64, 0)
            };
            (top, high)
        } else {
            let lower = fx.bcx.ins().ushr_imm_u(lo, count);
            let carry = fx.bcx.ins().ishl_imm_u(hi, 64 - count);
            (fx.bcx.ins().bor(lower, carry), top)
        }
    };
    fx.bcx.ins().iconcat(lo, hi)
}

fn rustle_wide_constant<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    op: BinOp,
    lhs: CValue<'tcx>,
    rhs: &Operand<'tcx>,
) -> Option<CValue<'tcx>> {
    use rustc_session::config::OptLevel;
    let ty = lhs.layout().ty;
    let signed = ty == fx.tcx.types.i128;
    if (!signed && ty != fx.tcx.types.u128)
        || fx.tcx.sess.target.arch != rustc_target::spec::Arch::X86_64
        || fx.tcx.sess.target.os != rustc_target::spec::Os::Linux
        || !matches!(fx.tcx.sess.opts.optimize, OptLevel::More | OptLevel::Aggressive)
        || fx.tcx.sess.opts.cg.no_prepopulate_passes
    {
        return None;
    }
    let c = crate::constant::eval_mir_constant(fx, rhs.constant()?).0.try_to_scalar_int()?;
    let bits = c.to_uint(c.size());
    let result = match op {
        BinOp::Shl | BinOp::ShlUnchecked | BinOp::Shr | BinOp::ShrUnchecked if bits < 128 => {
            let left = matches!(op, BinOp::Shl | BinOp::ShlUnchecked);
            let x = lhs.load_scalar(fx);
            rustle_wide_shift(fx, x, bits as i64, left, signed)
        }
        BinOp::Div | BinOp::Rem => {
            let negative = signed && (bits as i128) < 0;
            let magnitude = if negative { bits.wrapping_neg() } else { bits };
            // Keep zero and -1 on the normal path, including MIN / -1.
            if magnitude <= 1 || !magnitude.is_power_of_two() {
                return None;
            }
            let count = i64::from(magnitude.trailing_zeros());
            let x = lhs.load_scalar(fx);
            let mask = magnitude - 1;
            let lo = fx.bcx.ins().iconst(types::I64, mask as i64);
            let hi = fx.bcx.ins().iconst(types::I64, (mask >> 64) as i64);
            let mask = fx.bcx.ins().iconcat(lo, hi);
            // For signed division, bias negative dividends so an arithmetic
            // shift truncates toward zero. The remainder has the dividend's
            // sign regardless of the sign of the divisor.
            let (adjusted, bias) = if signed {
                let (_, hi) = fx.bcx.ins().isplit(x);
                let sign = fx.bcx.ins().sshr_imm_u(hi, 63);
                let sign = fx.bcx.ins().iconcat(sign, sign);
                let bias = fx.bcx.ins().band(sign, mask);
                (fx.bcx.ins().iadd(x, bias), Some(bias))
            } else {
                (x, None)
            };
            if op == BinOp::Rem {
                let low = fx.bcx.ins().band(adjusted, mask);
                if let Some(bias) = bias { fx.bcx.ins().isub(low, bias) } else { low }
            } else {
                let quot = rustle_wide_shift(fx, adjusted, count, false, signed);
                if negative { fx.bcx.ins().ineg(quot) } else { quot }
            }
        }
        _ => return None,
    };
    Some(CValue::by_val(result, lhs.layout()))
}
