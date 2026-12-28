// Widening a signaling half-precision NaN quiets it. An absolute value
// must change only the sign bit, including for signaling NaNs.
sym::simd_fabs if generic_args.type_at(0).is_simd()
    && generic_args.type_at(0).simd_size_and_type(fx.tcx).1 == fx.tcx.types.f16 =>
{
    intrinsic_args!(fx, args => (a); intrinsic);
    simd_for_each_lane(fx, a, ret, &|fx, _, _, x| {
        let bits = codegen_bitcast(fx, types::I16, x);
        let bits = fx.bcx.ins().band_imm_u(bits, 0x7fff);
        codegen_bitcast(fx, types::F16, bits)
    });
}

// Cranelift accepts f128 values but cannot directly select x86 arithmetic
// instructions for them. Reuse the scalar backend and its libm ABI.
sym::simd_add | sym::simd_sub | sym::simd_mul | sym::simd_div | sym::simd_rem
| sym::simd_neg | sym::simd_fabs | sym::simd_fma | sym::simd_relaxed_fma
| sym::simd_reduce_add_ordered | sym::simd_reduce_add_unordered
| sym::simd_reduce_mul_ordered | sym::simd_reduce_mul_unordered
| sym::simd_fsin | sym::simd_fcos | sym::simd_fexp | sym::simd_fexp2
| sym::simd_flog | sym::simd_flog2 | sym::simd_flog10 | sym::simd_fsqrt
| sym::simd_ceil | sym::simd_floor | sym::simd_trunc | sym::simd_round | sym::simd_round_ties_even
    if generic_args.type_at(0).is_simd()
        && generic_args.type_at(0).simd_size_and_type(fx.tcx).1 == fx.tcx.types.f128 =>
{
    match intrinsic {
        sym::simd_add | sym::simd_sub | sym::simd_mul | sym::simd_div | sym::simd_rem => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let op = match intrinsic {
                sym::simd_add => BinOp::Add,
                sym::simd_sub => BinOp::Sub,
                sym::simd_mul => BinOp::Mul,
                sym::simd_div => BinOp::Div,
                _ => BinOp::Rem,
            };
            simd_pair_for_each_lane_typed(fx, a, b, ret, &|fx, x, y| {
                crate::num::codegen_float_binop(fx, op, x, y)
            });
        }
        sym::simd_reduce_add_ordered | sym::simd_reduce_add_unordered
        | sym::simd_reduce_mul_ordered | sym::simd_reduce_mul_unordered => {
            let a = codegen_operand(fx, &args[0].node);
            let acc = args.get(1).map(|arg| codegen_operand(fx, &arg.node).load_scalar(fx));
            let op = match intrinsic {
                sym::simd_reduce_add_ordered | sym::simd_reduce_add_unordered => BinOp::Add,
                _ => BinOp::Mul,
            };
            simd_reduce(fx, a, acc, ret, &|fx, _, x, y| {
                codegen_f16_f128::codegen_f128_binop(fx, op, x, y)
            });
        }
        sym::simd_fma | sym::simd_relaxed_fma => {
            intrinsic_args!(fx, args => (a, b, c); intrinsic);
            simd_trio_for_each_lane(fx, a, b, c, ret, &|fx, _, _, x, y, z| {
                let param = AbiParam::new(types::F128);
                fx.lib_call("fmaf128", vec![param; 3], vec![param], &[x, y, z])[0]
            });
        }
        _ => {
            intrinsic_args!(fx, args => (a); intrinsic);
            simd_for_each_lane(fx, a, ret, &|fx, _, _, x| {
                let name = match intrinsic {
                    sym::simd_neg => return codegen_f16_f128::neg_f128(fx, x),
                    sym::simd_fabs => {
                        let bits = codegen_bitcast(fx, types::I128, x);
                        let (low, high) = fx.bcx.ins().isplit(bits);
                        let high = fx.bcx.ins().band_imm_u(high, i64::MAX);
                        let bits = fx.bcx.ins().iconcat(low, high);
                        return codegen_bitcast(fx, types::F128, bits);
                    }
                    sym::simd_fsin => "sinf128",
                    sym::simd_fcos => "cosf128",
                    sym::simd_fexp => "expf128",
                    sym::simd_fexp2 => "exp2f128",
                    sym::simd_flog => "logf128",
                    sym::simd_flog2 => "log2f128",
                    sym::simd_flog10 => "log10f128",
                    sym::simd_fsqrt => "sqrtf128",
                    sym::simd_ceil => "ceilf128",
                    sym::simd_floor => "floorf128",
                    sym::simd_trunc => "truncf128",
                    sym::simd_round => "roundf128",
                    sym::simd_round_ties_even => "rintf128",
                    _ => unreachable!(),
                };
                let param = AbiParam::new(types::F128);
                fx.lib_call(name, vec![param], vec![param], &[x])[0]
            });
        }
    }
}

// x86 has no direct Cranelift lowering for i128 division or remainder.
// Use the same compiler-builtins ABI as scalar i128 and u128 arithmetic.
sym::simd_div | sym::simd_rem
    if generic_args.type_at(0).is_simd()
        && [fx.tcx.types.i128, fx.tcx.types.u128]
            .contains(&generic_args.type_at(0).simd_size_and_type(fx.tcx).1) =>
{
    intrinsic_args!(fx, args => (a, b); intrinsic);
    let op = if intrinsic == sym::simd_div { BinOp::Div } else { BinOp::Rem };
    simd_pair_for_each_lane_typed(fx, a, b, ret, &|fx, x, y| {
        crate::num::codegen_int_binop(fx, op, x, y)
    });
}
