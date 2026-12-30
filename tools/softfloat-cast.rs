// Decode IEEE scalar bits without asking a native conversion instruction
// or an out-of-range libcall to implement Rust's saturating cast rules.
fn rustle_soft_to_int(
    fx: &mut FunctionCx<'_, '_, '_>,
    from: Value,
    to: Type,
    signed: bool,
) -> Value {
    let ty = fx.bcx.func.dfg.value_type(from);
    let (fraction, bias) = if ty == types::F32 { (23, 127) } else { (52, 1023) };
    let raw = codegen_bitcast(fx, ty.as_int(), from);
    let sign = fx.bcx.ins().icmp_imm_u(IntCC::SignedLessThan, raw, 0);
    let bits = clif_intcast(fx, raw, types::I64, false);
    let field = fx.bcx.ins().ushr_imm_u(bits, fraction);
    let all_ones = 2 * bias + 1;
    let exponent = fx.bcx.ins().band_imm_u(field, all_ones);
    let hidden = 1i64 << fraction;
    let mantissa = fx.bcx.ins().band_imm_u(bits, hidden - 1);
    let special = fx.bcx.ins().icmp_imm_u(IntCC::Equal, exponent, all_ones);
    let payload = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, mantissa, 0);
    let nan = fx.bcx.ins().band(special, payload);
    let below_one = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, exponent, bias);
    let zero_result = fx.bcx.ins().bor(below_one, nan);

    // Only shifts for in-range, normalized values contribute to the
    // result. CLIF masks shift counts, including the unselected arm.
    let significand = fx.bcx.ins().bor_imm_u(mantissa, hidden);
    let shift = fx.bcx.ins().iadd_imm_s(exponent, -(bias + fraction));
    let to_right = fx.bcx.ins().icmp_imm_u(IntCC::SignedLessThan, shift, 0);
    let distance = fx.bcx.ins().ineg(shift);
    let right = fx.bcx.ins().ushr(significand, distance);
    let left = fx.bcx.ins().ishl(significand, shift);
    let magnitude = fx.bcx.ins().select(to_right, right, left);

    let precision = to.bits() - u32::from(signed);
    let overflow = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThanOrEqual, exponent,
        bias + i64::from(precision));
    if to == types::I128 {
        // A significand is at most 53 bits. Form the high word from the
        // bits shifted out of the low word or from the full significand
        // when the shift crosses a word boundary.
        let zero = fx.bcx.ins().iconst(types::I64, 0);
        let high_only = fx.bcx.ins().icmp_imm_s(IntCC::SignedGreaterThanOrEqual, shift, 64);
        let grows = fx.bcx.ins().icmp_imm_s(IntCC::SignedGreaterThan, shift, 0);
        let low = fx.bcx.ins().select(high_only, zero, magnitude);
        let spill = fx.bcx.ins().select(grows, right, zero);
        let high = fx.bcx.ins().select(high_only, left, spill);
        let positive = fx.bcx.ins().iconcat(low, high);
        let full_zero = fx.bcx.ins().iconcat(zero, zero);
        let negative = if signed {
            let nonzero = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, low, 0);
            let borrow = fx.bcx.ins().uextend(types::I64, nonzero);
            let neg_low = fx.bcx.ins().ineg(low);
            let neg_high = fx.bcx.ins().ineg(high);
            let neg_high = fx.bcx.ins().isub(neg_high, borrow);
            fx.bcx.ins().iconcat(neg_low, neg_high)
        } else {
            full_zero
        };
        let (min, max) = type_min_max_value(&mut fx.bcx, to, signed);
        let saturated = fx.bcx.ins().select(sign, min, max);
        let converted = fx.bcx.ins().select(sign, negative, positive);
        let value = fx.bcx.ins().select(overflow, saturated, converted);
        return fx.bcx.ins().select(zero_result, full_zero, value);
    }
    let max_bits = (u64::MAX >> (64 - precision)) as i64;
    let max = fx.bcx.ins().iconst(types::I64, max_bits);
    let positive = fx.bcx.ins().select(overflow, max, magnitude);
    let zero = fx.bcx.ins().iconst(types::I64, 0);
    let negative = if signed {
        let min = fx.bcx.ins().iconst(types::I64, !max_bits);
        let neg = fx.bcx.ins().ineg(magnitude);
        fx.bcx.ins().select(overflow, min, neg)
    } else {
        zero
    };
    let value = fx.bcx.ins().select(sign, negative, positive);
    let result = fx.bcx.ins().select(zero_result, zero, value);
    clif_intcast(fx, result, to, signed)
}
