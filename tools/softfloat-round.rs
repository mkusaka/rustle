#[derive(Clone, Copy, PartialEq, Eq)]
enum SoftRound { Floor, Ceil, Trunc, Round, TiesEven }

// Round a scalar IEEE value in integer registers. Keep the sign of zero
// and leave integral numbers, infinities and NaN payloads unchanged.
fn rustle_soft_round(fx: &mut FunctionCx<'_, '_, '_>, op: SoftRound, x: Value) -> Value {
    let ty = fx.bcx.func.dfg.value_type(x);
    let (fraction, bias) = match ty {
        types::F16 => (10i64, 15i64),
        types::F32 => (23, 127),
        types::F64 => (52, 1023),
        _ => unreachable!(),
    };
    let bits = codegen_bitcast(fx, ty.as_int(), x);
    let raw = if ty == types::F64 { bits } else { fx.bcx.ins().uextend(types::I64, bits) };
    let sign_bit = 1i64 << (ty.bits() - 1);
    let sign = fx.bcx.ins().band_imm_u(raw, sign_bit);
    let mag = fx.bcx.ins().bxor(raw, sign);
    let exp = fx.bcx.ins().ushr_imm_u(mag, fraction);
    let small = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, exp, bias);
    let integral = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThanOrEqual, exp, bias + fraction);

    // For 1 <= |x| < 2^fraction, the first retained bit gives the
    // increment. Carry into the exponent handles crossing a power of two.
    let limit = fx.bcx.ins().iconst(types::I64, bias + fraction);
    let shift = fx.bcx.ins().isub(limit, exp);
    let one_bit = fx.bcx.ins().iconst(types::I64, 1);
    let step = fx.bcx.ins().ishl(one_bit, shift);
    let mask = fx.bcx.ins().iadd_imm_s(step, -1);
    let discarded = fx.bcx.ins().band(mag, mask);
    let truncated = fx.bcx.ins().isub(mag, discarded);
    let zero = fx.bcx.ins().iconst(types::I64, 0);
    let one = fx.bcx.ins().iconst(types::I64, bias << fraction);
    let (regular, tiny) = match op {
        SoftRound::Trunc => (truncated, zero),
        SoftRound::Floor | SoftRound::Ceil => {
            let direction = if op == SoftRound::Floor { IntCC::NotEqual } else { IntCC::Equal };
            let away = fx.bcx.ins().icmp_imm_u(direction, sign, 0);
            let inexact = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, discarded, 0);
            let nonzero = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, mag, 0);
            let up = fx.bcx.ins().band(away, inexact);
            let tiny_up = fx.bcx.ins().band(away, nonzero);
            let next = fx.bcx.ins().iadd(truncated, step);
            (fx.bcx.ins().select(up, next, truncated), fx.bcx.ins().select(tiny_up, one, zero))
        }
        SoftRound::Round | SoftRound::TiesEven => {
            let half = fx.bcx.ins().ushr_imm_u(step, 1);
            let (up, tiny_cc) = if op == SoftRound::Round {
                (fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, discarded, half),
                    IntCC::UnsignedGreaterThanOrEqual)
            } else {
                let above = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, discarded, half);
                let tie = fx.bcx.ins().icmp(IntCC::Equal, discarded, half);
                // At exponent zero the low exponent bit is the implicit
                // leading one because every supported exponent bias is odd.
                let last = fx.bcx.ins().band(truncated, step);
                let odd = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, last, 0);
                let tie_up = fx.bcx.ins().band(tie, odd);
                (fx.bcx.ins().bor(above, tie_up), IntCC::UnsignedGreaterThan)
            };
            let next = fx.bcx.ins().iadd(truncated, step);
            let tiny_up = fx.bcx.ins().icmp_imm_u(tiny_cc, mag, (bias - 1) << fraction);
            (fx.bcx.ins().select(up, next, truncated), fx.bcx.ins().select(tiny_up, one, zero))
        }
    };
    let rounded = fx.bcx.ins().select(small, tiny, regular);
    let magnitude = fx.bcx.ins().select(integral, mag, rounded);
    let value = fx.bcx.ins().bor(sign, magnitude);
    let bits = if ty == types::F64 { value } else { fx.bcx.ins().ireduce(ty.as_int(), value) };
    codegen_bitcast(fx, ty, bits)
}
