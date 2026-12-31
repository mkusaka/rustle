
// Both the carrying intrinsic and checked 128-bit multiplication need
// a complete product. No runtime overflow helper or stack result slot.
pub(crate) fn rustle_wide_mul_add(
    fx: &mut FunctionCx<'_, '_, '_>,
    a: Value,
    b: Value,
    c: Value,
    d: Value,
    signed: bool,
) -> (Value, Value) {
    let [(a0, a1), (b0, b1), (c0, c1), (d0, d1)] =
        [a, b, c, d].map(|v| fx.bcx.ins().isplit(v));
    // Each 64x64 product plus two 64-bit limbs fits exactly in
    // 128 bits. Feed the carry from each column into the next.
    let mut mac = |x, y, u, v| {
        let [x, y, u, v] = [x, y, u, v].map(|n| fx.bcx.ins().uextend(types::I128, n));
        let product = fx.bcx.ins().imul(x, y);
        let partial = fx.bcx.ins().iadd(product, u);
        let sum = fx.bcx.ins().iadd(partial, v);
        fx.bcx.ins().isplit(sum)
    };
    let (l0, carry) = mac(a0, b0, c0, d0);
    let (mid, carry1) = mac(a0, b1, carry, c1);
    let (l1, carry2) = mac(a1, b0, mid, d1);
    let (h0, h1) = mac(a1, b1, carry1, carry2);
    let low = fx.bcx.ins().iconcat(l0, l1);
    let mut high = fx.bcx.ins().iconcat(h0, h1);
    if signed {
        // Sign extending a factor subtracts the other factor from
        // the high half. Each negative addend subtracts one.
        let [sa, sb, sc, sd] = [a1, b1, c1, d1].map(|n| {
            let sign = fx.bcx.ins().sshr_imm_u(n, 63);
            fx.bcx.ins().sextend(types::I128, sign)
        });
        let adjust_a = fx.bcx.ins().band(sa, b);
        let adjust_b = fx.bcx.ins().band(sb, a);
        high = fx.bcx.ins().isub(high, adjust_a);
        high = fx.bcx.ins().isub(high, adjust_b);
        high = fx.bcx.ins().iadd(high, sc);
        high = fx.bcx.ins().iadd(high, sd);
    }
    (low, high)
}
