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
        // fmuladd permits contraction. Choose fused semantics on every lane.
        "llvm.fma" | "llvm.fmuladd" => 3,
        "llvm.pow" | "llvm.atan2" => 2,
        _ if rustle_float_libm(opcode).is_some() => 1,
        "llvm.canonicalize" | "llvm.fabs" | "llvm.sqrt" | "llvm.floor" | "llvm.ceil" | "llvm.trunc" | "llvm.round"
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
    // GNU libm may set errno on domain or range errors. Direct LLVM
    // math intrinsics leave it unchanged. Save once across all lanes.
    let errno = if rustle_x64(fx) && rustle_float_libm(opcode).is_some() {
        let ptr = AbiParam::new(fx.pointer_type);
        let address = fx.lib_call("__errno_location", vec![], vec![ptr], &[])[0];
        Some((address, fx.bcx.ins().load(types::I32, MemFlagsData::new(), address, 0)))
    } else {
        None
    };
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
                _ if crate::rustle_scalar_softfloat(fx.tcx.sess) => {
                    rustle_math_call(fx, "fma", &[x, y, z])
                }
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
    if let Some((address, saved)) = errno {
        fx.bcx.ins().store(MemFlagsData::new(), saved, address, 0);
    }
}

fn rustle_float_libm(opcode: &str) -> Option<[&'static str; 3]> {
    Some(match opcode {
        "llvm.asin" => ["asinf", "asin", "asinf128"],
        "llvm.acos" => ["acosf", "acos", "acosf128"],
        "llvm.atan" => ["atanf", "atan", "atanf128"],
        "llvm.atan2" => ["atan2f", "atan2", "atan2f128"],
        "llvm.tan" => ["tanf", "tan", "tanf128"],
        "llvm.sinh" => ["sinhf", "sinh", "sinhf128"],
        "llvm.cosh" => ["coshf", "cosh", "coshf128"],
        "llvm.tanh" => ["tanhf", "tanh", "tanhf128"],
        "llvm.exp10" => ["exp10f", "exp10", "exp10f128"],
        "llvm.sin" => ["sinf", "sin", "sinf128"],
        "llvm.cos" => ["cosf", "cos", "cosf128"],
        "llvm.exp" => ["expf", "exp", "expf128"],
        "llvm.exp2" => ["exp2f", "exp2", "exp2f128"],
        "llvm.log" => ["logf", "log", "logf128"],
        "llvm.log2" => ["log2f", "log2", "log2f128"],
        "llvm.log10" => ["log10f", "log10", "log10f128"],
        "llvm.pow" => ["powf", "pow", "powf128"],
        _ => return None,
    })
}

// Use the same compiler-builtins ABI for scalar, vector and direct
// intrinsics. Keep half and quad at their original widths throughout.
pub(super) fn rustle_math_call(
    fx: &mut FunctionCx<'_, '_, '_>,
    stem: &str,
    values: &[Value],
) -> Value {
    let ty = fx.bcx.func.dfg.value_type(values[0]);
    let suffix = match ty {
        types::F16 => "f16",
        types::F32 => "f",
        types::F64 => "",
        types::F128 => "f128",
        _ => unreachable!(),
    };
    let name = format!("{stem}{suffix}");
    let param = AbiParam::new(ty);
    fx.lib_call(&name, vec![param; values.len()], vec![param], values)[0]
}

pub(super) fn rustle_float_lane(
    fx: &mut FunctionCx<'_, '_, '_>,
    opcode: &str,
    x: Value,
    y: Option<Value>,
) -> Value {
    let ty = fx.bcx.func.dfg.value_type(x);
    if crate::rustle_scalar_softfloat(fx.tcx.sess) {
        let round = match opcode {
            "llvm.trunc" => Some(SoftRound::Trunc),
            "llvm.floor" => Some(SoftRound::Floor),
            "llvm.ceil" => Some(SoftRound::Ceil),
            "llvm.round" => Some(SoftRound::Round),
            "llvm.roundeven" => Some(SoftRound::TiesEven),
            "llvm.sqrt" => return rustle_math_call(fx, "sqrt", &[x]),
            "llvm.minimum" => return rustle_math_call(fx, "fminimum", &[x, y.unwrap()]),
            "llvm.maximum" => return rustle_math_call(fx, "fmaximum", &[x, y.unwrap()]),
            "llvm.minnum" | "llvm.minimumnum" => {
                return rustle_math_call(fx, "fminimum_num", &[x, y.unwrap()]);
            }
            "llvm.maxnum" | "llvm.maximumnum" => {
                return rustle_math_call(fx, "fmaximum_num", &[x, y.unwrap()]);
            }
            _ => None,
        };
        if let Some(mode) = round {
            return rustle_soft_round(fx, mode, x);
        }
    }
    if opcode == "llvm.canonicalize" {
        // Default IEEE mode preserves every non-NaN representation. Quiet
        // signaling NaNs without losing the sign or payload to a libcall.
        let parts = rustle_float_parts(fx, x);
        let nan = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, parts.mag, parts.infinity);
        let quiet = fx.bcx.ins().bor(parts.raw, parts.quiet_bit);
        let result = fx.bcx.ins().select(nan, quiet, parts.raw);
        return codegen_bitcast(fx, ty, result);
    }
    if matches!(opcode, "llvm.fabs" | "llvm.copysign") {
        // Never promote an f16 to change its sign. A promotion may quiet
        // signaling NaNs, but these operations must preserve every other bit.
        let bits = match ty {
            types::F16 => types::I16,
            types::F128 => types::I128,
            types::F32 | types::F64 if crate::rustle_scalar_softfloat(fx.tcx.sess) => ty.as_int(),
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

    if let Some([single, double, quad]) = rustle_float_libm(opcode) {
        // GNU libm has binary128 symbols. Half operands instead promote
        // exactly to f32 and the result narrows just once per lane.
        let (name, arg_ty) = match ty {
            types::F16 | types::F32 => (single, types::F32),
            types::F64 => (double, types::F64),
            types::F128 => (quad, types::F128),
            _ => unreachable!(),
        };
        let param = AbiParam::new(arg_ty);
        return match y {
            None => codegen_f16_f128::maybe_with_f16_to_f32(fx, x, |fx, x| {
                fx.lib_call(name, vec![param], vec![param], &[x])[0]
            }),
            Some(y) => codegen_f16_f128::maybe_with_f16_to_f32_pair(fx, x, y, |fx, x, y| {
                fx.lib_call(name, vec![param; 2], vec![param], &[x, y])[0]
            }),
        };
    }
    let Some(y) = y else {
        // As for Rust SIMD, promote half-precision operands exactly
        // before applying the unary operation and narrowing once.
        return codegen_f16_f128::maybe_with_f16_to_f32(fx, x, |fx, value| {
            let ty = fx.bcx.func.dfg.value_type(value);
            // Round using the current FPCR mode. FRINTX sets FPSR.IXC on
            // inexact results, FRINTI does not. CLIF nearest would force
            // ties-to-even and neither libc symbol exists on bare metal.
            if matches!(opcode, "llvm.rint" | "llvm.nearbyint")
                && matches!(ty, types::F32 | types::F64)
                && crate::rustle_aarch64_fp_abi(fx.tcx.sess)
            {
                let instruction: u32 = match (opcode, ty) {
                    ("llvm.rint", types::F32) => 0x1e27_4000,       // frintx s0, s0
                    ("llvm.rint", types::F64) => 0x1e67_4000,       // frintx d0, d0
                    ("llvm.nearbyint", types::F32) => 0x1e27_c000,  // frinti s0, s0
                    ("llvm.nearbyint", types::F64) => 0x1e67_c000,  // frinti d0, d0
                    _ => unreachable!(),
                };
                let param = AbiParam::new(ty);
                let sig = Signature {
                    params: vec![param],
                    returns: vec![param],
                    call_conv: fx.target_config.default_call_conv,
                };
                // A private leaf uses v0 for both argument and result.
                // BTI c is a hint on CPUs without branch protection.
                let code = [0xd503_245f_u32, instruction, 0xd65f_03c0];
                let bytes = code.map(u32::to_le_bytes);
                let id = fx.module.declare_anonymous_function(&sig).unwrap();
                fx.module.define_function_bytes(id, 4, bytes.as_flattened(), &[]).unwrap();
                let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
                let call = fx.bcx.ins().call(callee, &[value]);
                return fx.bcx.inst_results(call)[0];
            }
            let name = match (opcode, ty) {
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
pub(super) fn rustle_integer_exponent<'tcx>(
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
    let generic = intrinsic == "powi" && lanes.is_none();
    let powi = generic || intrinsic.starts_with("llvm.powi.");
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
    if !generic && intrinsic != format!("llvm.{opcode}.{prefix}f{width}.{exp_prefix}i32") {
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

struct RustleFloatParts {
    raw: Value,
    mag: Value,
    min_normal: Value,
    infinity: Value,
    quiet_bit: Value,
}

fn rustle_float_parts(fx: &mut FunctionCx<'_, '_, '_>, x: Value) -> RustleFloatParts {
    let (bits, exponent_bits) = match fx.bcx.func.dfg.value_type(x) {
        types::F16 => (types::I16, 5),
        types::F32 => (types::I32, 8),
        types::F64 => (types::I64, 11),
        types::F128 => (types::I128, 15),
        _ => unreachable!(),
    };
    let raw = codegen_bitcast(fx, bits, x);
    let (sign, magnitude) = type_min_max_value(&mut fx.bcx, bits, true);
    let mag = fx.bcx.ins().band(raw, magnitude);

    // The smallest normal has a single bit immediately above the fraction.
    // Derive all boundaries from the sign bit, including for binary128.
    let shift = fx.bcx.ins().iconst(types::I32, exponent_bits);
    let min_normal = fx.bcx.ins().ushr(sign, shift);
    let infinity = fx.bcx.ins().isub(sign, min_normal);
    let one = fx.bcx.ins().iconst(types::I32, 1);
    let quiet_bit = fx.bcx.ins().ushr(min_normal, one);
    RustleFloatParts { raw, mag, min_normal, infinity, quiet_bit }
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
    let ty = match intrinsic {
        "llvm.is.fpclass.f16" => tcx.types.f16,
        "llvm.is.fpclass.f32" => tcx.types.f32,
        "llvm.is.fpclass.f64" => tcx.types.f64,
        "llvm.is.fpclass.f128" => tcx.types.f128,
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
    let RustleFloatParts { raw, mag, min_normal, infinity, quiet_bit } = rustle_float_parts(fx, x);
    let negative = fx.bcx.ins().icmp(IntCC::NotEqual, raw, mag);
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
    let zero_bits = fx.bcx.ins().bxor(raw, raw);
    let is_zero = fx.bcx.ins().icmp(IntCC::Equal, mag, zero_bits);
    let tiny = fx.bcx.ins().select(is_zero, zero, subnormal);
    let small = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, mag, min_normal);
    let finite = fx.bcx.ins().select(small, tiny, normal);
    let is_finite = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, mag, infinity);
    let result = fx.bcx.ins().select(is_finite, finite, special);
    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
}

// The storage side of convert.*.fp16 is an i16 bit pattern, never a
// numeric integer cast. In particular, narrowing f64 or f128 via f32
// would round twice for inputs just above a binary16 halfway point.
fn rustle_convert_fp16<'tcx>(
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
    let [input] = args else { invalid() };
    let (opcode, width) = intrinsic.rsplit_once('.').unwrap();
    let to_half = opcode == "llvm.convert.to.fp16";
    let src = fx.monomorphize(input.node.ty(fx.mir, tcx));
    let dst = ret.layout().ty;
    let (float, bits) = if to_half { (src, dst) } else { (dst, src) };
    if !bits.is_integral() || fx.layout_of(bits).size.bits() != 16 || !float.is_floating_point() {
        invalid();
    }
    let ty = match (width, fx.layout_of(float).size.bits()) {
        ("f32", 32) => types::F32,
        ("f64", 64) => types::F64,
        ("f128", 128) => types::F128,
        _ => invalid(),
    };
    let input = codegen_operand(fx, &input.node).load_scalar(fx);
    let result = if to_half {
        let half = clif_int_or_float_cast(fx, input, false, types::F16, false);
        codegen_bitcast(fx, types::I16, half)
    } else {
        let half = codegen_bitcast(fx, types::F16, input);
        clif_int_or_float_cast(fx, half, false, ty, false)
    };
    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
}

fn rustle_frexp<'tcx>(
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
    let ty::Tuple(fields) = ret.layout().ty.kind() else { invalid() };
    let input_ty = fx.monomorphize(arg.node.ty(fx.mir, tcx));
    let split = |ty: Ty<'tcx>| {
        if ty.is_simd() {
            let (n, elem) = ty.simd_size_and_type(tcx);
            (Some(n), elem)
        } else {
            (None, ty)
        }
    };
    let (lanes, elem) = split(input_ty);
    if fields.len() != 2 || split(fields[0]) != (lanes, elem)
        || split(fields[1]) != (lanes, tcx.types.i32) || !elem.is_floating_point()
    {
        invalid();
    }
    let prefix = lanes.map_or_else(String::new, |n| format!("v{n}"));
    let width = fx.layout_of(elem).size.bits();
    if intrinsic != format!("llvm.frexp.{prefix}f{width}.{prefix}i32") {
        invalid();
    }
    let (frac_bits, bias) = match width {
        16 => (10, 15),
        32 => (23, 127),
        64 => (52, 1023),
        128 => (112, 16383),
        _ => invalid(),
    };
    let input = codegen_operand(fx, &arg.node);
    let fraction = ret.place_field(fx, rustc_abi::FieldIdx::from_usize(0));
    let exponent = ret.place_field(fx, rustc_abi::FieldIdx::from_usize(1));
    for i in 0..lanes.unwrap_or(1) {
        let (arg, dst, exp) = if lanes.is_some() {
            (input.value_lane(fx, i), fraction.place_lane(fx, i), exponent.place_lane(fx, i))
        } else {
            (input, fraction, exponent)
        };
        let x = arg.load_scalar(fx);
        let float = fx.bcx.func.dfg.value_type(x);
        let RustleFloatParts { raw, mag, min_normal, infinity, .. } = rustle_float_parts(fx, x);
        let to_i32 = |fx: &mut FunctionCx<'_, '_, '_>, value| match width {
            16 => fx.bcx.ins().uextend(types::I32, value),
            32 => value,
            _ => fx.bcx.ins().ireduce(types::I32, value),
        };

        // Normalize subnormals entirely in integer registers, even with FTZ enabled.
        let sub = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, mag, min_normal);
        let leading = fx.bcx.ins().clz(mag);
        let leading = to_i32(fx, leading);
        let shift = fx.bcx.ins().iadd_imm_s(leading, frac_bits + 1 - width as i64);
        let normalized = fx.bcx.ins().ishl(mag, shift);
        let bits = fx.bcx.ins().select(sub, normalized, mag);
        let mask = fx.bcx.ins().iadd_imm_s(min_normal, -1);
        let tail = fx.bcx.ins().band(bits, mask);
        let sign = fx.bcx.ins().bxor(raw, mag);
        let half = fx.bcx.ins().ushr_imm_u(infinity, 1);
        let half = fx.bcx.ins().band(half, infinity);
        let half = fx.bcx.ins().isub(half, min_normal);
        let signed_half = fx.bcx.ins().bor(sign, half);
        let mantissa = fx.bcx.ins().bor(signed_half, tail);
        let biased = fx.bcx.ins().ushr_imm_u(mag, frac_bits);
        let biased = to_i32(fx, biased);
        let normal_exp = fx.bcx.ins().iadd_imm_s(biased, 1 - bias);
        let sub_exp = fx.bcx.ins().iconst(types::I32, 2 - bias);
        let sub_exp = fx.bcx.ins().isub(sub_exp, shift);
        let power = fx.bcx.ins().select(sub, sub_exp, normal_exp);

        let zero = fx.bcx.ins().icmp_imm_s(IntCC::Equal, mag, 0);
        let special = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, mag, infinity);
        let keep = fx.bcx.ins().bor(zero, special);
        let result = fx.bcx.ins().select(keep, raw, mantissa);
        let result = codegen_bitcast(fx, float, result);
        let zero_exp = fx.bcx.ins().iconst(types::I32, 0);
        let power = fx.bcx.ins().select(keep, zero_exp, power);
        dst.write_cvalue(fx, CValue::by_val(result, dst.layout()));
        exp.write_cvalue(fx, CValue::by_val(power, exp.layout()));
    }
}
