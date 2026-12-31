        sym::disjoint_bitor
            if generic_args.type_at(0).is_integral() || generic_args.type_at(0).is_bool() =>
        {
            // The unsafe intrinsic requires disjoint operands. A plain OR
            // preserves every valid input, including bool and signed values.
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let (a, b) = (a.load_scalar(fx), b.load_scalar(fx));
            let value = fx.bcx.ins().bor(a, b);
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
        }
        sym::unchecked_funnel_shl | sym::unchecked_funnel_shr
            if generic_args.type_at(0).is_integral() =>
        {
            intrinsic_args!(fx, args => (a, b, shift); intrinsic);
            let a = a.load_scalar(fx);
            let b = b.load_scalar(fx);
            let count = shift.load_scalar(fx);
            // CLIF masks shifts to the operand width. A zero shift must
            // select one end of the concatenation, not OR the two halves.
            let complement = fx.bcx.ins().ineg(count);
            let (left, right, zero) = if intrinsic == sym::unchecked_funnel_shl {
                (count, complement, a)
            } else {
                (complement, count, b)
            };
            let hi = fx.bcx.ins().ishl(a, left);
            let lo = fx.bcx.ins().ushr(b, right);
            let joined = fx.bcx.ins().bor(hi, lo);
            let result = fx.bcx.ins().select(count, joined, zero);
            ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
        }
        sym::carrying_mul_add
            if generic_args.type_at(0).is_integral()
                && fx.layout_of(generic_args.type_at(0)).size.bits() <= 64 =>
        {
            // Rust returns an unsigned low half and a high half of the
            // original type. Sign extend both addends for signed inputs.
            intrinsic_args!(fx, args => (a, b, c, d); intrinsic);
            let signed = type_sign(a.layout().ty);
            let narrow = fx.clif_type(a.layout().ty).unwrap();
            let wide = Type::int((2 * narrow.bits()) as u16).unwrap();
            let [a, b, c, d] = [a, b, c, d].map(|arg| {
                let value = arg.load_scalar(fx);
                clif_intcast(fx, value, wide, signed)
            });
            let product = fx.bcx.ins().imul(a, b);
            let partial = fx.bcx.ins().iadd(product, c);
            let result = fx.bcx.ins().iadd(partial, d);
            let (low, high) = if wide == types::I128 {
                // Avoid a variable-width i128 shift on the common u64 path.
                fx.bcx.ins().isplit(result)
            } else {
                let high = fx.bcx.ins().ushr_imm_u(result, i64::from(narrow.bits()));
                (fx.bcx.ins().ireduce(narrow, result), fx.bcx.ins().ireduce(narrow, high))
            };
            ret.write_cvalue(fx, CValue::by_val_pair(low, high, ret.layout()));
        }
        sym::integer_min | sym::integer_max if ret.layout().size.bits() == 128 => {
            // CLIF has a wide comparison and select, but no native min/max.i128.
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let cc = if type_sign(a.layout().ty) {
                IntCC::SignedLessThan
            } else {
                IntCC::UnsignedLessThan
            };
            let (a, b) = (a.load_scalar(fx), b.load_scalar(fx));
            let less = fx.bcx.ins().icmp(cc, a, b);
            let (yes, no) = if intrinsic == sym::integer_min { (a, b) } else { (b, a) };
            let value = fx.bcx.ins().select(less, yes, no);
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
        }
        sym::carrying_mul_add
            if generic_args.type_at(0).is_integral()
                && fx.layout_of(generic_args.type_at(0)).size.bits() == 128 =>
        {
            intrinsic_args!(fx, args => (a, b, c, d); intrinsic);
            let signed = type_sign(a.layout().ty);
            let [a, b, c, d] = [a, b, c, d].map(|arg| arg.load_scalar(fx));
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
            ret.write_cvalue(fx, CValue::by_val_pair(low, high, ret.layout()));
        }
