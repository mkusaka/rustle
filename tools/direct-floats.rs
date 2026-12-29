// Direct fixed-size floating point intrinsics. In particular, Rust's
// min/max helpers have nsz semantics and cannot implement ordered zeros.
fn rustle_direct_float<'tcx>(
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
    let (opcode, suffix) = intrinsic.rsplit_once('.').unwrap();
    let arity = match opcode {
        "llvm.fma" => 3,
        "llvm.sin" | "llvm.cos" | "llvm.exp" | "llvm.exp2"
        | "llvm.log" | "llvm.log2" | "llvm.log10" | "llvm.pow" => {
            if !suffix.ends_with("f32") && !suffix.ends_with("f64") {
                tcx.dcx().span_fatal(span, format!("unsupported llvm intrinsic {intrinsic}"));
            }
            if opcode == "llvm.pow" { 2 } else { 1 }
        }
        "llvm.fabs" | "llvm.sqrt" | "llvm.floor" | "llvm.ceil" | "llvm.trunc" | "llvm.round"
        | "llvm.roundeven" | "llvm.nearbyint" | "llvm.rint" => 1,
        _ => 2,
    };
    if args.len() != arity {
        invalid();
    }
    let validate = |ty: Ty<'tcx>| {
        let (lanes, elem) = if ty.is_simd() {
            let (count, elem) = ty.simd_size_and_type(tcx);
            (Some(count), elem)
        } else {
            (None, ty)
        };
        if !elem.is_floating_point() {
            invalid();
        }
        let width = fx.layout_of(elem).size.bits();
        let encoded = match lanes {
            Some(n) => format!("v{n}f{width}"),
            None => format!("f{width}"),
        };
        if suffix != encoded {
            invalid();
        }
        lanes
    };
    let lanes = validate(ret.layout().ty);
    for operand in args {
        let _ = validate(fx.monomorphize(operand.node.ty(fx.mir, tcx)));
    }

    let a = codegen_operand(fx, &args[0].node);
    let b = args.get(1).map(|arg| codegen_operand(fx, &arg.node));
    let c = args.get(2).map(|arg| codegen_operand(fx, &arg.node));
    for i in 0..lanes.unwrap_or(1) {
        let (x, y, z, dst) = if lanes.is_some() {
            (
                a.value_lane(fx, i),
                b.map(|v| v.value_lane(fx, i)),
                c.map(|v| v.value_lane(fx, i)),
                ret.place_lane(fx, i),
            )
        } else {
            (a, b, c, ret)
        };
        let x = x.load_scalar(fx);
        let y = y.map(|v| v.load_scalar(fx));
        let value = if let Some(z) = z {
            let y = y.unwrap();
            let z = z.load_scalar(fx);
            match fx.bcx.func.dfg.value_type(x) {
                // Use the same double-precision fused operation as Rust
                // SIMD. A single-precision intermediate can round twice.
                types::F16 => codegen_f16_f128::fma_f16(fx, x, y, z),
                types::F128 => {
                    let param = AbiParam::new(types::F128);
                    fx.lib_call("fmaf128", vec![param; 3], vec![param], &[x, y, z])[0]
                }
                _ => fx.bcx.ins().fma(x, y, z),
            }
        } else {
            rustle_float_lane(fx, opcode, x, y)
        };
        dst.write_cvalue(fx, CValue::by_val(value, dst.layout()));
    }
}

fn rustle_float_lane(
    fx: &mut FunctionCx<'_, '_, '_>,
    opcode: &str,
    x: Value,
    y: Option<Value>,
) -> Value {
    let ty = fx.bcx.func.dfg.value_type(x);
    if matches!(opcode, "llvm.fabs" | "llvm.copysign") {
        // Never promote an f16 to change its sign. A promotion may quiet
        // signaling NaNs, but these operations must preserve every other bit.
        let bits = match ty {
            types::F16 => types::I16,
            types::F128 => types::I128,
            _ => {
                return match y {
                    Some(y) => fx.bcx.ins().fcopysign(x, y),
                    None => fx.bcx.ins().fabs(x),
                };
            }
        };
        let (sign, magnitude) = type_min_max_value(&mut fx.bcx, bits, true);
        let raw = codegen_bitcast(fx, bits, x);
        let mut result = fx.bcx.ins().band(raw, magnitude);
        if let Some(y) = y {
            let raw = codegen_bitcast(fx, bits, y);
            let sign = fx.bcx.ins().band(raw, sign);
            result = fx.bcx.ins().bor(result, sign);
        }
        return codegen_bitcast(fx, ty, result);
    }

    let Some(y) = y else {
        // As for Rust SIMD, promote half-precision operands exactly
        // before applying the unary operation and narrowing once.
        return codegen_f16_f128::maybe_with_f16_to_f32(fx, x, |fx, value| {
            let ty = fx.bcx.func.dfg.value_type(value);
            let name = match (opcode, ty) {
                ("llvm.sin", types::F32) => "sinf",
                ("llvm.sin", types::F64) => "sin",
                ("llvm.cos", types::F32) => "cosf",
                ("llvm.cos", types::F64) => "cos",
                ("llvm.exp", types::F32) => "expf",
                ("llvm.exp", types::F64) => "exp",
                ("llvm.exp2", types::F32) => "exp2f",
                ("llvm.exp2", types::F64) => "exp2",
                ("llvm.log", types::F32) => "logf",
                ("llvm.log", types::F64) => "log",
                ("llvm.log2", types::F32) => "log2f",
                ("llvm.log2", types::F64) => "log2",
                ("llvm.log10", types::F32) => "log10f",
                ("llvm.log10", types::F64) => "log10",
                ("llvm.sqrt", types::F128) => "sqrtf128",
                ("llvm.sqrt", _) => return fx.bcx.ins().sqrt(value),
                ("llvm.floor", types::F128) => "floorf128",
                ("llvm.ceil", types::F128) => "ceilf128",
                ("llvm.trunc", types::F128) => "truncf128",
                ("llvm.roundeven", types::F128) => "roundevenf128",
                ("llvm.floor", _) => return fx.bcx.ins().floor(value),
                ("llvm.ceil", _) => return fx.bcx.ins().ceil(value),
                ("llvm.trunc", _) => return fx.bcx.ins().trunc(value),
                ("llvm.roundeven", _) => return fx.bcx.ins().nearest(value),
                ("llvm.round", types::F32) => "roundf",
                ("llvm.round", types::F64) => "round",
                ("llvm.round", types::F128) => "roundf128",
                ("llvm.rint", types::F32) => "rintf",
                ("llvm.rint", types::F64) => "rint",
                ("llvm.rint", types::F128) => "rintf128",
                ("llvm.nearbyint", types::F32) => "nearbyintf",
                ("llvm.nearbyint", types::F64) => "nearbyint",
                ("llvm.nearbyint", types::F128) => "nearbyintf128",
                _ => unreachable!(),
            };
            let param = AbiParam::new(ty);
            fx.lib_call(name, vec![param], vec![param], &[value])[0]
        });
    };
    if opcode == "llvm.pow" {
        let name = if ty == types::F32 { "powf" } else { "pow" };
        let param = AbiParam::new(ty);
        return fx.lib_call(name, vec![param; 2], vec![param], &[x, y])[0];
    }
    let minimum = opcode.starts_with("llvm.min");
    let extreme = if ty == types::F128 {
        if minimum {
            codegen_f16_f128::fmin_f128(fx, x, y)
        } else {
            codegen_f16_f128::fmax_f128(fx, x, y)
        }
    } else {
        codegen_f16_f128::maybe_with_f16_to_f32_pair(fx, x, y, |fx, a, b| {
            if minimum {
                fx.bcx.ins().fmin(a, b)
            } else {
                fx.bcx.ins().fmax(a, b)
            }
        })
    };
    if matches!(opcode, "llvm.minimum" | "llvm.maximum") {
        return extreme;
    }
    // With exactly one NaN, return the number. For a signaling NaN
    // this is also a permitted choice for the older minnum/maxnum.
    // Otherwise keep the IEEE result, including opposite signed zeros.
    let x_num = codegen_f16_f128::fcmp(fx, FloatCC::Equal, x, x);
    let y_num = codegen_f16_f128::fcmp(fx, FloatCC::Equal, y, y);
    let one_nan = fx.bcx.ins().bxor(x_num, y_num);
    let number = fx.bcx.ins().select(x_num, x, y);
    fx.bcx.ins().select(one_nan, number, extreme)
}

// powi broadcasts one signed exponent. ldexp has one exponent per lane.
fn rustle_integer_exponent<'tcx>(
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
    let [base, exponent] = args else { invalid() };
    let split = |ty: Ty<'tcx>| {
        if ty.is_simd() {
            let (n, elem) = ty.simd_size_and_type(tcx);
            (Some(n), elem)
        } else {
            (None, ty)
        }
    };
    let (lanes, elem) = split(ret.layout().ty);
    let powi = intrinsic.starts_with("llvm.powi.");
    let exp_lanes = if powi { None } else { lanes };
    if split(fx.monomorphize(base.node.ty(fx.mir, tcx))) != (lanes, elem)
        || split(fx.monomorphize(exponent.node.ty(fx.mir, tcx))) != (exp_lanes, tcx.types.i32)
        || ![tcx.types.f16, tcx.types.f32, tcx.types.f64, tcx.types.f128].contains(&elem)
    {
        invalid();
    }
    let prefix = lanes.map_or_else(String::new, |n| format!("v{n}"));
    let exp_prefix = if powi { "" } else { prefix.as_str() };
    let opcode = if powi { "powi" } else { "ldexp" };
    let width = fx.layout_of(elem).size.bits();
    if intrinsic != format!("llvm.{opcode}.{prefix}f{width}.{exp_prefix}i32") {
        invalid();
    }

    // Match core::intrinsics::powi. Preserve the signed i32 exponent
    // even for f16, where a floating exponent would lose odd parity.
    let name = match (powi, width) {
        (true, 16 | 32) => "__powisf2",
        (true, 64) => "__powidf2",
        (true, 128) => "__powitf2",
        (false, 16 | 32) => "ldexpf",
        (false, 64) => "ldexp",
        (false, 128) => "ldexpf128",
        _ => unreachable!(),
    };
    let exponent_param = lib_call_arg_param(fx.tcx, types::I32, true);
    let x = codegen_operand(fx, &base.node);
    let n = codegen_operand(fx, &exponent.node);
    let scalar = exp_lanes.is_none().then(|| n.load_scalar(fx));
    for i in 0..lanes.unwrap_or(1) {
        let (x, dst) = if lanes.is_some() {
            (x.value_lane(fx, i), ret.place_lane(fx, i))
        } else {
            (x, ret)
        };
        let x = x.load_scalar(fx);
        let power = scalar.unwrap_or_else(|| n.value_lane(fx, i).load_scalar(fx));
        // Widen only binary16. In particular, __powitf2 takes a full
        // binary128 value and returns binary128 without narrowing.
        let value = codegen_f16_f128::maybe_with_f16_to_f32(fx, x, |fx, x| {
            let param = AbiParam::new(fx.bcx.func.dfg.value_type(x));
            fx.lib_call(name, vec![param, exponent_param], vec![param], &[x, power])[0]
        });
        dst.write_cvalue(fx, CValue::by_val(value, dst.layout()));
    }
}

// Signedness comes from the operation even for a raw unsigned Rust result.
fn rustle_saturating_float_cast<'tcx>(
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
    let [arg] = args else { invalid() };
    let split = |ty: Ty<'tcx>| {
        if ty.is_simd() {
            let (count, elem) = ty.simd_size_and_type(tcx);
            (Some(count), elem)
        } else {
            (None, ty)
        }
    };
    let (src_lanes, src) = split(fx.monomorphize(arg.node.ty(fx.mir, tcx)));
    let (dst_lanes, dst) = split(ret.layout().ty);
    if src_lanes != dst_lanes || !src.is_floating_point() || !dst.is_integral() {
        invalid();
    }
    let lanes = src_lanes.map_or_else(String::new, |n| format!("v{n}"));
    let from = fx.layout_of(src).size.bits();
    let to = fx.layout_of(dst).size.bits();
    let signed = intrinsic.starts_with("llvm.fptosi.sat.");
    let op = if signed { "fptosi" } else { "fptoui" };
    if intrinsic != format!("llvm.{op}.sat.{lanes}i{to}.{lanes}f{from}") {
        invalid();
    }
    let input = codegen_operand(fx, &arg.node);
    let ty = fx.clif_type(dst).unwrap();
    if src_lanes.is_some() {
        simd_for_each_lane(fx, input, ret, &|fx, _, _, value| {
            clif_int_or_float_cast(fx, value, false, ty, signed)
        });
    } else {
        let value = input.load_scalar(fx);
        let result = clif_int_or_float_cast(fx, value, false, ty, signed);
        ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
    }
}

// LLVM's i1 result maps to a Rust bool. Keep every comparison in the
// integer domain so signaling NaNs survive and DAZ cannot erase subnormals.
fn rustle_fpclass<'tcx>(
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
    let [input, mask] = args else { invalid() };
    let (ty, bits, exponent_bits) = match intrinsic {
        "llvm.is.fpclass.f16" => (tcx.types.f16, types::I16, 5),
        "llvm.is.fpclass.f32" => (tcx.types.f32, types::I32, 8),
        "llvm.is.fpclass.f64" => (tcx.types.f64, types::I64, 11),
        "llvm.is.fpclass.f128" => (tcx.types.f128, types::I128, 15),
        _ => invalid(),
    };
    let mask_ty = fx.monomorphize(mask.node.ty(fx.mir, tcx));
    if !ret.layout().ty.is_bool() || fx.monomorphize(input.node.ty(fx.mir, tcx)) != ty
        || (mask_ty != tcx.types.i32 && mask_ty != tcx.types.u32)
    {
        invalid();
    }
    let Some(mask) = mask.node.constant()
        .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
    else {
        tcx.dcx().span_fatal(span, format!("{intrinsic} requires a constant i32 class mask"));
    };
    let mask = mask.to_u32();
    if mask & !0x3ff != 0 {
        tcx.dcx().span_fatal(span, format!("unsupported bits in {intrinsic} class mask"));
    }

    let x = codegen_operand(fx, &input.node).load_scalar(fx);
    let raw = codegen_bitcast(fx, bits, x);
    let (sign, magnitude) = type_min_max_value(&mut fx.bcx, bits, true);
    let mag = fx.bcx.ins().band(raw, magnitude);
    let negative = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, raw, magnitude);

    // The smallest normal has a single bit immediately above the fraction.
    // Derive all boundaries from the sign bit, including for binary128.
    let shift = fx.bcx.ins().iconst(types::I32, exponent_bits);
    let min_normal = fx.bcx.ins().ushr(sign, shift);
    let infinity = fx.bcx.ins().isub(sign, min_normal);
    let one = fx.bcx.ins().iconst(types::I32, 1);
    let quiet_bit = fx.bcx.ins().ushr(min_normal, one);
    let first_quiet = fx.bcx.ins().iadd(infinity, quiet_bit);

    // Bits 0 and 1 cover either NaN sign. Bits 2..5 encode negative
    // classes from infinity to zero and 6..9 mirror them for positives.
    let matches: [Value; 10] = std::array::from_fn(|i| {
        fx.bcx.ins().iconst(types::I8, i64::from((mask >> i) & 1))
    });
    let [inf, normal, subnormal, zero] = [2usize, 3, 4, 5].map(|i| {
        fx.bcx.ins().select(negative, matches[i], matches[11 - i])
    });
    let quiet = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, mag, first_quiet);
    let nan = fx.bcx.ins().select(quiet, matches[1], matches[0]);
    let is_nan = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, mag, infinity);
    let special = fx.bcx.ins().select(is_nan, nan, inf);
    let zero_bits = fx.bcx.ins().bxor(sign, sign);
    let is_zero = fx.bcx.ins().icmp(IntCC::Equal, mag, zero_bits);
    let tiny = fx.bcx.ins().select(is_zero, zero, subnormal);
    let small = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, mag, min_normal);
    let finite = fx.bcx.ins().select(small, tiny, normal);
    let is_finite = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, mag, infinity);
    let result = fx.bcx.ins().select(is_finite, finite, special);
    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
}
