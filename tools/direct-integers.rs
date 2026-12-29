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
    let ty = fx.monomorphize(input.node.ty(fx.mir, tcx));

    // Validate all types before emitting loads or stores. In particular,
    // distinguish a one-element vector from a scalar of the same width.
    let validate = |ty: Ty<'tcx>| {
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
    let (lanes, width) = validate(ty);
    validate(ret.layout().ty);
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

    let [other] = rest else { invalid() };
    validate(fx.monomorphize(other.node.ty(fx.mir, tcx)));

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
