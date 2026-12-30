
// NEON uses the signed low byte of the shift count. CLIF masks counts
// modulo lane width, so handle exact-width and larger shifts separately.
fn neon_shift(fx: &mut FunctionCx<'_, '_, '_>, op: &str, x: Value, shift: Value) -> Value {
    let ty = fx.bcx.func.dfg.value_type(x);
    let bits = i64::from(ty.bits());
    let signed = op.starts_with('s') && op != "sqshlu";
    let count = if ty == types::I8 {
        shift
    } else {
        let byte = fx.bcx.ins().ireduce(types::I8, shift);
        fx.bcx.ins().sextend(ty, byte)
    };
    let zero = fx.bcx.ins().iconst(ty, 0);
    let one = fx.bcx.ins().iconst(ty, 1);
    let x = if op == "sqshlu" { fx.bcx.ins().smax(x, zero) } else { x };
    let negative = fx.bcx.ins().icmp(IntCC::SignedLessThan, count, zero);
    let width = fx.bcx.ins().iconst(ty, bits);
    let too_far = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, count, width);
    let raw = fx.bcx.ins().ishl(x, count);
    let mut left = fx.bcx.ins().select(too_far, zero, raw);
    if op.contains('q') {
        // Reverse a legal shift to detect lost bits, including a sign change.
        let restored = if signed { fx.bcx.ins().sshr(left, count) } else { fx.bcx.ins().ushr(left, count) };
        let lost = fx.bcx.ins().icmp(IntCC::NotEqual, restored, x);
        let limit = if signed {
            let min = fx.bcx.ins().ishl_imm_u(one, bits - 1);
            let max = fx.bcx.ins().bnot(min);
            let neg = fx.bcx.ins().icmp(IntCC::SignedLessThan, x, zero);
            fx.bcx.ins().select(neg, min, max)
        } else {
            fx.bcx.ins().bnot(zero)
        };
        left = fx.bcx.ins().select(lost, limit, left);
    }
    let distance = fx.bcx.ins().ineg(count);
    let large = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, distance, width);
    let raw = if signed { fx.bcx.ins().sshr(x, distance) } else { fx.bcx.ins().ushr(x, distance) };
    let fill = if signed { fx.bcx.ins().sshr_imm_u(x, bits - 1) } else { zero };
    let mut right = fx.bcx.ins().select(large, fill, raw);
    if op.contains('r') {
        // Add the last discarded bit instead of adding a potentially
        // overflowing bias before shifting. At width, the sign bit rounds
        // negative signed lanes to zero and high unsigned lanes to one.
        let prev = fx.bcx.ins().isub(distance, one);
        let shifted = fx.bcx.ins().ushr(x, prev);
        let carry = fx.bcx.ins().band(shifted, one);
        let rounded = fx.bcx.ins().iadd(right, carry);
        let beyond = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, distance, width);
        right = fx.bcx.ins().select(beyond, zero, rounded);
    }
    fx.bcx.ins().select(negative, right, left)
}
