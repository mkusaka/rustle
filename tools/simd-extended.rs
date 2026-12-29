// stdarch's _mm{,256}_cvtph_ps uses simd_cast. The scalar
// __extendhfsf2 helper can preserve signaling NaNs. F16C must quiet them
// while preserving sign and payload, including when used with a mask.
sym::simd_cast if rustle_x64(fx) && generic_args.type_at(0).is_simd()
    && ret.layout().ty.is_simd() && {
        let (n, elem) = generic_args.type_at(0).simd_size_and_type(fx.tcx);
        matches!(n, 4 | 8) && elem == fx.tcx.types.f16
            && ret.layout().ty.simd_size_and_type(fx.tcx) == (n, fx.tcx.types.f32)
            && fx.tcx.asm_target_features(fx.instance.def_id()).contains(&Symbol::intern("f16c"))
    } =>
{
    use rustc_ast::ast::{InlineAsmOptions, InlineAsmTemplatePiece};
    use rustc_target::asm::{InlineAsmReg, InlineAsmRegOrRegClass, X86InlineAsmReg as Reg};
    use crate::inline_asm::{CInlineAsmOperand, codegen_inline_asm_inner};

    intrinsic_args!(fx, args => (a); intrinsic);
    let input = |r, value| CInlineAsmOperand::In {
        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
    };
    let slot = CPlace::new_stack_slot(fx, ret.layout());
    let operands = [
        input(Reg::ax, a.force_stack(fx).0.get_addr(fx)),
        input(Reg::cx, slot.to_ptr().get_addr(fx)),
    ];
    // The xmm form reads exactly eight bytes, even for an unpadded f16x4.
    let asm = if ret.layout().size.bytes() == 16 {
        "vcvtph2ps xmm0, [rax]\nvmovups [rcx], xmm0"
    } else {
        "vcvtph2ps ymm0, [rax]\nvmovups [rcx], ymm0"
    };
    codegen_inline_asm_inner(
        fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands, InlineAsmOptions::NOSTACK,
    );
    let result = slot.to_cvalue(fx);
    ret.write_cvalue(fx, result);
}
// Keep complete 128-bit chunks in XMM registers. SSE2 supports integer
// add/sub up to 64-bit lanes, but saturation only for bytes and words.
// Check live bytes rather than ABI size to exclude padded, odd lane counts.
sym::simd_and | sym::simd_or | sym::simd_xor | sym::simd_add | sym::simd_sub
| sym::simd_saturating_add | sym::simd_saturating_sub
    if rustle_x64(fx) && ret.try_to_ptr().is_some() && ret.layout().ty.is_simd() && {
        let (n, elem) = ret.layout().ty.simd_size_and_type(fx.tcx);
        let width = match elem.kind() {
            ty::Int(i) => i.bit_width(),
            ty::Uint(i) => i.bit_width(),
            _ => None,
        };
        width.is_some_and(|bits| matches!(n * (bits / 8), 16 | 32 | 64)
            && match intrinsic {
                sym::simd_saturating_add | sym::simd_saturating_sub => bits <= 16,
                sym::simd_add | sym::simd_sub => bits <= 64,
                _ => true,
            })
    } =>
{
    intrinsic_args!(fx, args => (x, y); intrinsic);
    let (_, elem) = ret.layout().ty.simd_size_and_type(fx.tcx);
    let signed = matches!(elem.kind(), ty::Int(_));
    let chunk_ty = match fx.layout_of(elem).size.bytes() {
        2 => types::I16X8,
        4 => types::I32X4,
        8 => types::I64X2,
        _ => types::I8X16, // Includes bitwise operations on 128-bit integers.
    };
    let a = x.force_stack(fx).0;
    let b = y.force_stack(fx).0;
    // Read all chunks before storing to a potentially overlapping return place.
    let chunks: Vec<_> = (0..ret.layout().size.bytes()).step_by(16).map(|offset| {
        let offset = offset.cast_signed();
        let x = a.offset_i64(fx, offset).load(fx, chunk_ty, MemFlagsData::new());
        let y = b.offset_i64(fx, offset).load(fx, chunk_ty, MemFlagsData::new());
        let value = match intrinsic {
            sym::simd_and => fx.bcx.ins().band(x, y),
            sym::simd_or => fx.bcx.ins().bor(x, y),
            sym::simd_xor => fx.bcx.ins().bxor(x, y),
            sym::simd_add => fx.bcx.ins().iadd(x, y),
            sym::simd_sub => fx.bcx.ins().isub(x, y),
            sym::simd_saturating_add if signed => fx.bcx.ins().sadd_sat(x, y),
            sym::simd_saturating_add => fx.bcx.ins().uadd_sat(x, y),
            sym::simd_saturating_sub if signed => fx.bcx.ins().ssub_sat(x, y),
            sym::simd_saturating_sub => fx.bcx.ins().usub_sat(x, y),
            _ => unreachable!(),
        };
        (offset, value)
    }).collect();
    for (offset, value) in chunks {
        ret.to_ptr().offset_i64(fx, offset).store(fx, value, MemFlagsData::new());
    }
}

// The packed SSE4.1 and AVX ceil/floor intrinsics use simd_ceil and
// simd_floor. Scalar libcalls can return a signaling NaN unchanged.
sym::simd_ceil | sym::simd_floor
    if rustle_x64(fx) && ret.layout().ty.is_simd() && generic_args.type_at(0) == ret.layout().ty && {
        let (n, elem) = ret.layout().ty.simd_size_and_type(fx.tcx);
        let features = fx.tcx.asm_target_features(fx.instance.def_id());
        match (n, elem.kind()) {
            (4, ty::Float(FloatTy::F32)) | (2, ty::Float(FloatTy::F64)) =>
                features.contains(&Symbol::intern("sse4.1")),
            (8, ty::Float(FloatTy::F32)) | (4, ty::Float(FloatTy::F64)) =>
                features.contains(&Symbol::intern("avx")),
            _ => false,
        }
    } =>
{
    use rustc_ast::ast::{InlineAsmOptions, InlineAsmTemplatePiece};
    use rustc_target::asm::{InlineAsmReg, InlineAsmRegOrRegClass, X86InlineAsmReg as Reg};
    use crate::inline_asm::{CInlineAsmOperand, codegen_inline_asm_inner};

    intrinsic_args!(fx, args => (a); intrinsic);
    let input = |r, value| CInlineAsmOperand::In {
        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
    };
    let slot = CPlace::new_stack_slot(fx, ret.layout());
    let operands = [
        input(Reg::ax, a.force_stack(fx).0.get_addr(fx)),
        input(Reg::cx, slot.to_ptr().get_addr(fx)),
    ];
    let (v, reg) = if ret.layout().size.bytes() == 32 { ("v", "ymm0") } else { ("", "xmm0") };
    let (_, elem) = ret.layout().ty.simd_size_and_type(fx.tcx);
    let suffix = if elem == fx.tcx.types.f32 { "ps" } else { "pd" };
    // Direction is explicit. Suppress precision exceptions, not invalid.
    let mode = if intrinsic == sym::simd_ceil { 10 } else { 9 };
    let asm = format!(
        "{v}movups {reg}, [rax]\n{v}round{suffix} {reg}, {reg}, {mode}\n{v}movups [rcx], {reg}"
    );
    codegen_inline_asm_inner(
        fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands, InlineAsmOptions::NOSTACK,
    );
    let result = slot.to_cvalue(fx);
    ret.write_cvalue(fx, result);
}

sym::simd_splat if rustle_x64(fx) && ret.try_to_ptr().is_some() && ret.layout().ty.is_simd() && {
    let (n, elem) = ret.layout().ty.simd_size_and_type(fx.tcx);
    matches!(n, 16 | 32 | 64) && (elem == fx.tcx.types.i8 || elem == fx.tcx.types.u8)
        && generic_args.type_at(1) == elem
} => {
    intrinsic_args!(fx, args => (value); intrinsic);
    let lane = value.load_scalar(fx);
    let chunk = fx.bcx.ins().splat(types::I8X16, lane);
    for offset in (0..ret.layout().size.bytes()).step_by(16) {
        ret.to_ptr().offset_i64(fx, offset.cast_signed()).store(fx, chunk, MemFlagsData::new());
    }
}

// A valid mask lane is zero or all ones, including every byte of a
// wider lane. Fold full XMM chunks before extracting their sign bits.
// Use the live lane count, never the ABI size of a padded vector.
sym::simd_reduce_any | sym::simd_reduce_all
    if rustle_x64(fx) && generic_args.type_at(0).is_simd() && ret.layout().ty.is_bool() && {
        let (n, elem) = generic_args.type_at(0).simd_size_and_type(fx.tcx);
        let live = n * fx.layout_of(elem).size.bytes();
        elem.is_integral() && matches!(live, 16 | 32 | 64)
            && fx.layout_of(generic_args.type_at(0)).size.bytes() == live
    } =>
{
    intrinsic_args!(fx, args => (mask); intrinsic);
    let all = intrinsic == sym::simd_reduce_all;
    let bytes = mask.layout().size.bytes();
    let addr = mask.force_stack(fx).0;
    let mut folded = addr.load(fx, types::I8X16, MemFlagsData::new());
    for offset in (16..bytes).step_by(16) {
        let chunk = addr.offset_i64(fx, offset.cast_signed()).load(fx, types::I8X16, MemFlagsData::new());
        folded = if all {
            fx.bcx.ins().band(folded, chunk)
        } else {
            fx.bcx.ins().bor(folded, chunk)
        };
    }
    let bits = fx.bcx.ins().vhigh_bits(types::I16, folded);
    let value = if all {
        fx.bcx.ins().icmp_imm_s(IntCC::Equal, bits, -1)
    } else {
        fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, bits, 0)
    };
    ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
}

// stdarch's byte movemask first compares signed bytes with zero, then
// extracts the sign bits. Keep whole XMM chunks for both that operation
// and byte equality. Leave padded layouts and array masks to the generic path.
sym::simd_eq | sym::simd_lt | sym::simd_bitmask
    if rustle_x64(fx) && generic_args.type_at(0).is_simd() && {
        let (n, elem) = generic_args.type_at(0).simd_size_and_type(fx.tcx);
        let result = ret.layout().ty;
        matches!(n, 16 | 32 | 64)
            && (elem == fx.tcx.types.i8 || (elem == fx.tcx.types.u8 && intrinsic != sym::simd_lt))
            && if intrinsic == sym::simd_bitmask {
                matches!(result.kind(), ty::Uint(i) if i.bit_width() == Some(n))
            } else {
                result.is_simd() && result.simd_size_and_type(fx.tcx) == (n, fx.tcx.types.i8)
            }
    } =>
{
    let (a, b) = if intrinsic == sym::simd_bitmask {
        intrinsic_args!(fx, args => (a); intrinsic);
        (a, None)
    } else {
        intrinsic_args!(fx, args => (a, b); intrinsic);
        (a, Some(b.force_stack(fx).0))
    };
    let bytes = a.layout().size.bytes();
    let a = a.force_stack(fx).0;
    if let Some(b) = b {
        let cc = if intrinsic == sym::simd_eq { IntCC::Equal } else { IntCC::SignedLessThan };
        let mut chunks = smallvec::SmallVec::<[(i64, Value); 4]>::new();
        for offset in (0..bytes).step_by(16) {
            let offset = offset.cast_signed();
            let x = a.offset_i64(fx, offset).load(fx, types::I8X16, MemFlagsData::new());
            let y = b.offset_i64(fx, offset).load(fx, types::I8X16, MemFlagsData::new());
            chunks.push((offset, fx.bcx.ins().icmp(cc, x, y)));
        }
        let output = if ret.try_to_ptr().is_some() { ret } else { CPlace::new_stack_slot(fx, ret.layout()) };
        for (offset, value) in chunks {
            output.to_ptr().offset_i64(fx, offset).store(fx, value, MemFlagsData::new());
        }
        if ret.try_to_ptr().is_none() {
            let value = output.to_cvalue(fx);
            ret.write_cvalue(fx, value);
        }
    } else {
        // Lane zero is the low bit on x86. Join the 16-bit masks directly
        // in an integer register instead of reloading a temporary array.
        let ty = fx.clif_type(ret.layout().ty).unwrap();
        let mut bits = fx.bcx.ins().iconst(ty, 0);
        for offset in (0..bytes).step_by(16) {
            let x = a.offset_i64(fx, offset.cast_signed()).load(fx, types::I8X16, MemFlagsData::new());
            let mask = fx.bcx.ins().vhigh_bits(types::I16, x);
            let mask = if ty == types::I16 { mask } else { fx.bcx.ins().uextend(ty, mask) };
            let mask = fx.bcx.ins().ishl_imm_u(mask, offset.cast_signed());
            bits = fx.bcx.ins().bor(bits, mask);
        }
        ret.write_cvalue(fx, CValue::by_val(bits, ret.layout()));
    }
}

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
                    // rintf128 follows the current rounding mode. Match llvm.roundeven instead.
                    sym::simd_round_ties_even => "roundevenf128",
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
