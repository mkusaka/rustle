// Emulate direct LLVM integer calls without importing any LLVM symbols.
// The opcode controls signedness even for declarations with unsigned Rust lanes.
fn rustle_direct_integer<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    intrinsic: &str,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
    span: Span,
) {
    let tcx = fx.tcx;
    let invalid = || -> ! {
        tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"))
    };
    let Some((input, rest)) = args.split_first() else { invalid() };
    let (opcode, suffix) = intrinsic.rsplit_once('.').unwrap();
    let (opcode, output_suffix) = if intrinsic.starts_with("llvm.scmp.")
        || intrinsic.starts_with("llvm.ucmp.")
    {
        let Some((name @ ("llvm.scmp" | "llvm.ucmp"), result)) = opcode.rsplit_once('.') else {
            invalid()
        };
        (name, result)
    } else {
        (opcode, suffix)
    };
    let ty = fx.monomorphize(input.node.ty(fx.mir, tcx));

    // Validate all types before emitting loads or stores. In particular,
    // distinguish a one-element vector from a scalar of the same width.
    let validate = |ty: Ty<'tcx>, suffix: &str| {
        let (lanes, elem) = if ty.is_simd() {
            let (count, elem) = ty.simd_size_and_type(tcx);
            (Some(count), elem)
        } else {
            (None, ty)
        };
        if !elem.is_integral() {
            invalid();
        }
        let width = fx.layout_of(elem).size.bits();
        let encoded = match lanes {
            Some(n) => format!("v{n}i{width}"),
            None => format!("i{width}"),
        };
        if suffix != encoded {
            invalid();
        }
        (lanes, width)
    };
    let (lanes, width) = validate(ty, suffix);
    let with_overflow = opcode.ends_with(".with.overflow");
    if with_overflow {
        // Scalar intrinsics return { iN, i1 }. Rust's (integer, bool)
        // tuple represents the flag as an i8 in memory. A vector of i1
        // flags requires a different ABI and is intentionally excluded.
        let ty::Tuple(fields) = ret.layout().ty.kind() else { invalid() };
        if lanes.is_some()
            || fields.len() != 2
            || !fields[1].is_bool()
            || !matches!(ret.layout().backend_repr, BackendRepr::ScalarPair { .. })
        {
            invalid();
        }
        validate(fields[0], suffix);
    } else {
        if validate(ret.layout().ty, output_suffix).0 != lanes {
            invalid();
        }
    }
    let flag = matches!(opcode, "llvm.ctlz" | "llvm.cttz" | "llvm.abs");
    if flag || matches!(opcode, "llvm.ctpop" | "llvm.bitreverse" | "llvm.bswap") {
        if flag {
            let [poison] = rest else { invalid() };
            if !poison.node.ty(fx.mir, tcx).is_bool() || poison.node.constant().is_none() {
                invalid();
            }
        } else if !rest.is_empty() || (opcode == "llvm.bswap" && width % 16 != 0) {
            invalid();
        }

        let input = codegen_operand(fx, &input.node);
        // Defined results on zero and signed MIN also refine poison when
        // a caller has promised those values cannot occur.
        let unary = |fx: &mut FunctionCx<'_, '_, '_>, value| match opcode {
            "llvm.ctlz" => fx.bcx.ins().clz(value),
            "llvm.cttz" => fx.bcx.ins().ctz(value),
            "llvm.ctpop" => fx.bcx.ins().popcnt(value),
            "llvm.abs" => fx.bcx.ins().iabs(value),
            "llvm.bitreverse" => fx.bcx.ins().bitrev(value),
            "llvm.bswap" => fx.bcx.ins().bswap(value),
            _ => invalid(),
        };
        if ty.is_simd() {
            simd_for_each_lane(fx, input, ret, &|fx, _, _, lane| unary(fx, lane));
        } else {
            let value = input.load_scalar(fx);
            let result = unary(fx, value);
            ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
        }
        return;
    }

    let (rest, scale) = if matches!(opcode,
        "llvm.sdiv.fix" | "llvm.udiv.fix" | "llvm.sdiv.fix.sat" | "llvm.udiv.fix.sat"
        | "llvm.smul.fix" | "llvm.umul.fix" | "llvm.smul.fix.sat" | "llvm.umul.fix.sat"
    ) {
        let [_, scale] = rest else { invalid() };
        let ty = fx.monomorphize(scale.node.ty(fx.mir, tcx));
        if (ty != tcx.types.i32 && ty != tcx.types.u32)
            || scale.node.constant().is_none()
        {
            invalid();
        }
        let Some(scale) = crate::constant::mir_operand_get_const_val(fx, &scale.node) else {
            invalid()
        };
        let scale = u64::from(scale.to_u32());
        if scale > width || (scale == width && opcode.starts_with("llvm.s")) {
            invalid();
        }
        (&rest[..1], Some(scale))
    } else {
        (rest, None)
    };
    let (other, shift) = if matches!(opcode, "llvm.fshl" | "llvm.fshr") {
        let [other, shift] = rest else { invalid() };
        validate(fx.monomorphize(shift.node.ty(fx.mir, tcx)), suffix);
        (other, Some(shift))
    } else {
        let [other] = rest else { invalid() };
        (other, None)
    };
    validate(fx.monomorphize(other.node.ty(fx.mir, tcx)), suffix);

    let (signed_ty, unsigned_ty) = match width {
        8 => (tcx.types.i8, tcx.types.u8),
        16 => (tcx.types.i16, tcx.types.u16),
        32 => (tcx.types.i32, tcx.types.u32),
        64 => (tcx.types.i64, tcx.types.u64),
        128 => (tcx.types.i128, tcx.types.u128),
        _ => invalid(),
    };
    let a = codegen_operand(fx, &input.node);
    let b = codegen_operand(fx, &other.node);
    if with_overflow {
        let (op, elem) = match opcode {
            "llvm.sadd.with.overflow" => (BinOp::Add, signed_ty),
            "llvm.uadd.with.overflow" => (BinOp::Add, unsigned_ty),
            "llvm.ssub.with.overflow" => (BinOp::Sub, signed_ty),
            "llvm.usub.with.overflow" => (BinOp::Sub, unsigned_ty),
            "llvm.smul.with.overflow" => (BinOp::Mul, signed_ty),
            "llvm.umul.with.overflow" => (BinOp::Mul, unsigned_ty),
            _ => invalid(),
        };
        let layout = fx.layout_of(elem);
        let x = CValue::by_val(a.load_scalar(fx), layout);
        let y = CValue::by_val(b.load_scalar(fx), layout);
        let pair = crate::num::codegen_checked_int_binop(fx, op, x, y);
        let (value, overflow) = pair.load_scalar_pair(fx);
        ret.write_cvalue(fx, CValue::by_val_pair(value, overflow, ret.layout()));
        return;
    }

    let shifts = shift.map(|s| codegen_operand(fx, &s.node));
    for index in 0..lanes.unwrap_or(1) {
        let (x, y, dst) = if lanes.is_some() {
            (
                a.value_lane(fx, index),
                b.value_lane(fx, index),
                ret.place_lane(fx, index),
            )
        } else {
            (a, b, ret)
        };
        let x = x.load_scalar(fx);
        let y = y.load_scalar(fx);
        let value = match opcode {
            "llvm.sdiv.fix" | "llvm.udiv.fix" | "llvm.sdiv.fix.sat" | "llvm.udiv.fix.sat" => {
                rustle_fixed_quotient(fx, x, y, scale.unwrap(), opcode)
            }
            "llvm.smul.fix" | "llvm.umul.fix" | "llvm.smul.fix.sat" | "llvm.umul.fix.sat" => {
                rustle_fixed_product(fx, x, y, scale.unwrap(), opcode)
            }
            "llvm.fshl" | "llvm.fshr" => {
                let shifts = shifts.unwrap();
                let shift = if lanes.is_some() { shifts.value_lane(fx, index) } else { shifts };
                let count = shift.load_scalar(fx);
                // LLVM takes the count modulo the lane width. Keep just its
                // low bits, including for i128, before testing for zero.
                let count = clif_intcast(fx, count, types::I32, false);
                let count = fx.bcx.ins().band_imm_u(count, (width - 1).cast_signed());
                let complement = fx.bcx.ins().ineg(count);
                let (left, right, zero) = if opcode == "llvm.fshl" {
                    (count, complement, x)
                } else {
                    (complement, count, y)
                };
                // CLIF masks the complementary count too. At zero both
                // shifts would be identities, so select just one operand.
                let hi = fx.bcx.ins().ishl(x, left);
                let lo = fx.bcx.ins().ushr(y, right);
                let joined = fx.bcx.ins().bor(hi, lo);
                fx.bcx.ins().select(count, joined, zero)
            }
            "llvm.sshl.sat" | "llvm.ushl.sat" => {
                // Lossless shifts round-trip with the same signedness.
                // Counts >= width are poison for these intrinsics.
                let signed = opcode == "llvm.sshl.sat";
                let count = clif_intcast(fx, y, types::I32, false);
                let shifted = fx.bcx.ins().ishl(x, count);
                let original = if signed {
                    fx.bcx.ins().sshr(shifted, count)
                } else {
                    fx.bcx.ins().ushr(shifted, count)
                };
                let ty = fx.bcx.func.dfg.value_type(x);
                let (min, max) = type_min_max_value(&mut fx.bcx, ty, signed);
                let limit = if signed {
                    let negative = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, x, 0);
                    fx.bcx.ins().select(negative, min, max)
                } else {
                    max
                };
                let fits = fx.bcx.ins().icmp(IntCC::Equal, original, x);
                fx.bcx.ins().select(fits, shifted, limit)
            }
            "llvm.scmp" | "llvm.ucmp" => {
                // Unlike subtraction, two strict comparisons cannot overflow.
                let cc = if opcode == "llvm.scmp" {
                    IntCC::SignedLessThan
                } else {
                    IntCC::UnsignedLessThan
                };
                let lt = fx.bcx.ins().icmp(cc, x, y);
                let gt = fx.bcx.ins().icmp(cc, y, x);
                let ordering = fx.bcx.ins().isub(gt, lt);
                let result = match dst.layout().size.bits() {
                    8 => types::I8,
                    16 => types::I16,
                    32 => types::I32,
                    64 => types::I64,
                    128 => types::I128,
                    _ => invalid(),
                };
                clif_intcast(fx, ordering, result, true)
            }
            "llvm.smin" => fx.bcx.ins().smin(x, y),
            "llvm.smax" => fx.bcx.ins().smax(x, y),
            "llvm.umin" => fx.bcx.ins().umin(x, y),
            "llvm.umax" => fx.bcx.ins().umax(x, y),
            _ => {
                let (op, elem) = match opcode {
                    "llvm.sadd.sat" => (BinOp::Add, signed_ty),
                    "llvm.uadd.sat" => (BinOp::Add, unsigned_ty),
                    "llvm.ssub.sat" => (BinOp::Sub, signed_ty),
                    "llvm.usub.sat" => (BinOp::Sub, unsigned_ty),
                    _ => invalid(),
                };
                let layout = fx.layout_of(elem);
                let x = CValue::by_val(x, layout);
                let y = CValue::by_val(y, layout);
                crate::num::codegen_saturating_int_binop(fx, op, x, y).load_scalar(fx)
            }
        };
        dst.write_cvalue(fx, CValue::by_val(value, dst.layout()));
    }
}

// Compute both halves before applying the scale, so neither precision nor
// overflow information is lost. Use four 64-bit limbs for a 256-bit product.
fn rustle_fixed_product(
    fx: &mut FunctionCx<'_, '_, '_>,
    x: Value,
    y: Value,
    scale: u64,
    opcode: &str,
) -> Value {
    let signed = opcode.starts_with("llvm.smul");
    let ty = fx.bcx.func.dfg.value_type(x);
    let width = i64::from(ty.bits());
    let scale = scale.cast_signed();
    let shift = |fx: &mut FunctionCx<'_, '_, '_>, value, bits: i64, signed| {
        let count = fx.bcx.ins().iconst(types::I32, bits);
        if signed {
            fx.bcx.ins().sshr(value, count)
        } else {
            fx.bcx.ins().ushr(value, count)
        }
    };
    let low = fx.bcx.ins().imul(x, y);
    let high = if ty == types::I128 {
        let lower = |fx: &mut FunctionCx<'_, '_, '_>, v| {
            let half = fx.bcx.ins().ireduce(types::I64, v);
            fx.bcx.ins().uextend(types::I128, half)
        };
        let a = lower(fx, x);
        let b = lower(fx, y);
        let c = shift(fx, x, 64, false);
        let d = shift(fx, y, 64, false);
        let ab = fx.bcx.ins().imul(a, b);
        let carry = shift(fx, ab, 64, false);
        let bc = fx.bcx.ins().imul(b, c);
        let s = fx.bcx.ins().iadd(bc, carry);
        let carry = shift(fx, s, 64, false);
        let rem = lower(fx, s);
        let ad = fx.bcx.ins().imul(a, d);
        let t = fx.bcx.ins().iadd(ad, rem);
        let next = shift(fx, t, 64, false);
        let cd = fx.bcx.ins().imul(c, d);
        let top = fx.bcx.ins().iadd(cd, next);
        let top = fx.bcx.ins().iadd(top, carry);
        if signed {
            let sx = shift(fx, x, 127, true);
            let sy = shift(fx, y, 127, true);
            let dx = fx.bcx.ins().band(sx, y);
            let dy = fx.bcx.ins().band(sy, x);
            let top = fx.bcx.ins().isub(top, dx);
            fx.bcx.ins().isub(top, dy)
        } else {
            top
        }
    } else {
        let wide = match ty {
            types::I8 => types::I16,
            types::I16 => types::I32,
            types::I32 => types::I64,
            types::I64 => types::I128,
            _ => unreachable!(),
        };
        let a = clif_intcast(fx, x, wide, signed);
        let b = clif_intcast(fx, y, wide, signed);
        let product = fx.bcx.ins().imul(a, b);
        let upper = shift(fx, product, width, false);
        fx.bcx.ins().ireduce(ty, upper)
    };
    if scale == width {
        return high;
    }
    let result = if scale == 0 {
        low
    } else {
        let count = fx.bcx.ins().iconst(types::I32, width - scale);
        let hi = fx.bcx.ins().ishl(high, count);
        let lo = shift(fx, low, scale, false);
        fx.bcx.ins().bor(hi, lo)
    };
    if !opcode.ends_with(".sat") {
        return result;
    }
    let (min, max) = type_min_max_value(&mut fx.bcx, ty, signed);
    let (extra, expected, limit) = if signed {
        let negative = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, high, 0);
        let limit = fx.bcx.ins().select(negative, min, max);
        let expected = shift(fx, result, width - 1, true);
        (shift(fx, high, scale, true), expected, limit)
    } else {
        (shift(fx, high, scale, false), min, max)
    };
    let fits = fx.bcx.ins().icmp(IntCC::Equal, extra, expected);
    fx.bcx.ins().select(fits, result, limit)
}

// Restoring division. Shift the numerator out of the low half as quotient
// bits enter. Magnitudes avoid signed MIN / -1 traps and a 256-bit helper.
fn rustle_fixed_quotient(
    fx: &mut FunctionCx<'_, '_, '_>,
    x: Value,
    y: Value,
    scale: u64,
    opcode: &str,
) -> Value {
    let ty = fx.bcx.func.dfg.value_type(x);
    let width = i64::from(ty.bits());
    let scale = scale.cast_signed();
    let (zero, maximum) = type_min_max_value(&mut fx.bcx, ty, false);
    let (a, b, sign) = if opcode.starts_with("llvm.sdiv") {
        let sign = fx.bcx.ins().bxor(x, y);
        let neg = fx.bcx.ins().icmp(IntCC::SignedLessThan, sign, zero);
        (fx.bcx.ins().iabs(x), fx.bcx.ins().iabs(y), Some(neg))
    } else {
        (x, y, None)
    };
    let (high, low) = if scale == 0 {
        (zero, a)
    } else if scale == width {
        (a, zero)
    } else {
        let right = fx.bcx.ins().iconst(types::I32, width - scale);
        let left = fx.bcx.ins().iconst(types::I32, scale);
        (fx.bcx.ins().ushr(a, right), fx.bcx.ins().ishl(a, left))
    };
    let overflow = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, high, b);
    let count = fx.bcx.ins().iconst(types::I32, width);
    let top = fx.bcx.ins().iconst(types::I32, width - 1);
    let step = fx.bcx.create_block();
    let done = fx.bcx.create_block();
    let rem = fx.bcx.append_block_param(step, ty);
    let bits = fx.bcx.append_block_param(step, ty);
    let left = fx.bcx.append_block_param(step, types::I32);
    fx.bcx.ins().jump(step, &[high.into(), low.into(), count.into()]);
    fx.bcx.switch_to_block(step);
    let carry = fx.bcx.ins().icmp(IntCC::SignedLessThan, rem, zero);
    let incoming = fx.bcx.ins().ushr(bits, top);
    let twice = fx.bcx.ins().iadd(rem, rem);
    let next = fx.bcx.ins().bor(twice, incoming);
    let ge = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, next, b);
    let take = fx.bcx.ins().bor(carry, ge);
    let sub = fx.bcx.ins().isub(next, b);
    let rem = fx.bcx.ins().select(take, sub, next);
    let bit = clif_intcast(fx, take, ty, false);
    let q = fx.bcx.ins().iadd(bits, bits);
    let q = fx.bcx.ins().bor(q, bit);
    let one = fx.bcx.ins().iconst(types::I32, 1);
    let left = fx.bcx.ins().isub(left, one);
    fx.bcx.ins().brif(left, step, &[rem.into(), q.into(), left.into()], done, &[]);
    fx.bcx.switch_to_block(done);
    if let Some(negative) = sign {
        let negated = fx.bcx.ins().ineg(q);
        let result = fx.bcx.ins().select(negative, negated, q);
        if !opcode.ends_with(".sat") {
            return result;
        }
        let (min, max) = type_min_max_value(&mut fx.bcx, ty, true);
        // MIN's unsigned bit pattern is the maximum negative magnitude.
        let limit = fx.bcx.ins().select(negative, min, max);
        let too_large = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, q, limit);
        let clamp = fx.bcx.ins().bor(overflow, too_large);
        fx.bcx.ins().select(clamp, limit, result)
    } else if opcode.ends_with(".sat") {
        fx.bcx.ins().select(overflow, maximum, q)
    } else {
        q
    }
}
