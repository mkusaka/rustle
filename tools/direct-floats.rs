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
    let unary = matches!(
        opcode,
        "llvm.fabs" | "llvm.floor" | "llvm.ceil" | "llvm.trunc" | "llvm.round"
            | "llvm.roundeven" | "llvm.nearbyint" | "llvm.rint"
    );
    let (first, second) = match (unary, args) {
        (true, [a]) => (a, None),
        (false, [a, b]) => (a, Some(b)),
        _ => invalid(),
    };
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

    let a = codegen_operand(fx, &first.node);
    let b = second.map(|arg| codegen_operand(fx, &arg.node));
    for i in 0..lanes.unwrap_or(1) {
        let (x, y, dst) = if lanes.is_some() {
            (
                a.value_lane(fx, i),
                b.map(|v| v.value_lane(fx, i)),
                ret.place_lane(fx, i),
            )
        } else {
            (a, b, ret)
        };
        let x = x.load_scalar(fx);
        let y = y.map(|v| v.load_scalar(fx));
        let value = rustle_float_lane(fx, opcode, x, y);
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
        // Every finite half is exact in f32 and rounding to an integer
        // introduces no second rounding when the result narrows to f16.
        return codegen_f16_f128::maybe_with_f16_to_f32(fx, x, |fx, value| {
            let ty = fx.bcx.func.dfg.value_type(value);
            let name = match (opcode, ty) {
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
