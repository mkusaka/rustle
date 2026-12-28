// Match arms for cg_clif's generic SIMD dispatcher.
sym::simd_bitmask | sym::simd_select_bitmask => {
    let select = intrinsic == sym::simd_select_bitmask;
    let (vector, other, mask) = if select {
        intrinsic_args!(fx, args => (m, a, b); intrinsic);
        (a, Some(b), Some(m))
    } else {
        intrinsic_args!(fx, args => (a); intrinsic);
        (a, None, None)
    };
    let ty = vector.layout().ty;
    if !ty.is_simd() {
        report_simd_type_validation_error(fx, intrinsic, span, ty);
        return;
    }
    let (n, lane_ty) = ty.simd_size_and_type(fx.tcx);
    if !select && !lane_ty.is_integral() {
        fx.tcx.dcx().span_fatal(span, "simd_bitmask requires integer vector elements");
    }

    // A scalar mask is rounded up to a power of two. Byte arrays are
    // rounded to whole bytes only, including those wider than a u128.
    let width = n.max(8).next_power_of_two();
    let mask_layout = mask.map_or(ret.layout(), |m| m.layout());
    let bytes = match mask_layout.ty.kind() {
        ty::Uint(i) if i.bit_width() == Some(width) => width / 8,
        ty::Int(i) if select && i.bit_width() == Some(width) => width / 8,
        ty::Array(t, len)
            if matches!(t.kind(), ty::Uint(ty::UintTy::U8)) && len.try_to_target_usize(fx.tcx) == Some(n.div_ceil(8)) =>
        {
            n.div_ceil(8)
        }
        _ => fx.tcx.dcx().span_fatal(span, format!(
            "invalid {intrinsic} mask type {}, expected u{width} or [u8; {}]",
            mask_layout.ty, n.div_ceil(8)
        )),
    };

    // Compute the packed output separately from the input vector. No
    // type punning or wider loads from partially filled byte arrays.
    let output = CPlace::new_stack_slot(fx, ret.layout());
    let storage = match mask {
        Some(m) => m.force_stack(fx).0,
        None => output.to_ptr(),
    };
    let big = fx.tcx.sess.target.endian == Endian::Big;
    let layout = fx.layout_of(lane_ty);
    for group in 0..bytes {
        let offset = if big { bytes - group - 1 } else { group };
        let addr = storage.offset_i64(fx, offset.cast_signed());
        let mut packed = if select {
            addr.load(fx, types::I8, MemFlagsData::trusted())
        } else {
            fx.bcx.ins().iconst(types::I8, 0)
        };
        for bit in 0..8 {
            let index = group * 8 + bit;
            if index >= n {
                break;
            }
            let lane = if big { n - index - 1 } else { index };
            let a = vector.value_lane(fx, lane).load_scalar(fx);
            if let Some(other) = other {
                let b = other.value_lane(fx, lane).load_scalar(fx);
                let test = fx.bcx.ins().band_imm_u(packed, 1 << bit);
                let value = fx.bcx.ins().select(test, a, b);
                output.place_lane(fx, lane).write_cvalue(fx, CValue::by_val(value, layout));
            } else {
                let sign = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, a, 0);
                let shifted = fx.bcx.ins().ishl_imm_u(sign, bit.cast_signed());
                packed = fx.bcx.ins().bor(packed, shifted);
            }
        }
        if !select {
            addr.store(fx, packed, MemFlagsData::trusted());
        }
    }
    let value = output.to_cvalue(fx);
    ret.write_cvalue(fx, value);
}

sym::simd_funnel_shl | sym::simd_funnel_shr | sym::simd_carryless_mul => {
    let (x, y, shift) = if intrinsic == sym::simd_carryless_mul {
        intrinsic_args!(fx, args => (a, b); intrinsic);
        (a, b, None)
    } else {
        intrinsic_args!(fx, args => (a, b, k); intrinsic);
        (a, b, Some(k))
    };
    if !x.layout().ty.is_simd() {
        report_simd_type_validation_error(fx, intrinsic, span, x.layout().ty);
        return;
    }
    let (n, lane_ty) = x.layout().ty.simd_size_and_type(fx.tcx);
    if !lane_ty.is_integral() {
        fx.tcx.dcx().span_fatal(span, format!("{intrinsic} requires integer vector elements"));
    }
    let layout = fx.layout_of(lane_ty);
    let width = layout.size.bits();
    for lane in 0..n {
        let a = x.value_lane(fx, lane).load_scalar(fx);
        let b = y.value_lane(fx, lane).load_scalar(fx);
        let result = if let Some(shift) = shift {
            let count = shift.value_lane(fx, lane).load_scalar(fx);
            let count = clif_intcast(fx, count, types::I32, false);
            let complement = fx.bcx.ins().ineg(count);
            let (left, right, zero) = if intrinsic == sym::simd_funnel_shl {
                (count, complement, a)
            } else {
                (complement, count, b)
            };
            let hi = fx.bcx.ins().ishl(a, left);
            let lo = fx.bcx.ins().ushr(b, right);
            let joined = fx.bcx.ins().bor(hi, lo);
            // Cranelift masks shift counts, so a zero count needs only one half.
            fx.bcx.ins().select(count, joined, zero)
        } else {
            let clif_ty = fx.clif_type(lane_ty).unwrap();
            let zero = type_zero_value(&mut fx.bcx, clif_ty);
            let mut product = zero;
            for bit in 0..width {
                let factor = fx.bcx.ins().ushr_imm_u(b, bit.cast_signed());
                let enabled = fx.bcx.ins().band_imm_u(factor, 1);
                let term = fx.bcx.ins().ishl_imm_u(a, bit.cast_signed());
                let term = fx.bcx.ins().select(enabled, term, zero);
                product = fx.bcx.ins().bxor(product, term);
            }
            product
        };
        ret.place_lane(fx, lane).write_cvalue(fx, CValue::by_val(result, layout));
    }
}
