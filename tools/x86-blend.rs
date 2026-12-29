        "llvm.x86.sse41.pblendvb" | "llvm.x86.sse41.blendvps" | "llvm.x86.sse41.blendvpd"
        | "llvm.x86.avx2.pblendvb" | "llvm.x86.avx.blendv.ps.256"
        | "llvm.x86.avx.blendv.pd.256" => {
            let wide = !intrinsic.starts_with("llvm.x86.sse41.");
            let bytes = intrinsic.ends_with(".pblendvb");
            let single = intrinsic.ends_with("vps") || intrinsic.ends_with(".ps.256");
            let lanes = if bytes { 16 } else if single { 4 } else { 2 };
            let lanes = if wide { 2 * lanes } else { lanes };
            let valid = |ty: Ty<'tcx>| {
                if !ty.is_simd() { return false; }
                let (count, element) = ty.simd_size_and_type(fx.tcx);
                count == lanes && if bytes {
                    element == fx.tcx.types.u8 || element == fx.tcx.types.i8
                } else if single {
                    element == fx.tcx.types.f32
                } else {
                    element == fx.tcx.types.f64
                }
            };
            if args.len() != 3 || !valid(ret.layout().ty)
                || !args.iter().all(|op| valid(fx.monomorphize(op.node.ty(fx.mir, fx.tcx))))
            {
                fx.tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"));
            }
            intrinsic_args!(fx, args => (a, b, mask); intrinsic);
            let bits = if bytes { fx.tcx.types.u8 } else if single { fx.tcx.types.u32 } else { fx.tcx.types.u64 };
            // BLENDV selects the entire second lane using only the sign bit.
            // Use integer views to keep NaN payloads and signed zero intact.
            let tmp = CPlace::new_stack_slot(fx, ret.layout());
            for i in 0..lanes {
                let x = a.value_typed_lane(fx, bits, i).load_scalar(fx);
                let y = b.value_typed_lane(fx, bits, i).load_scalar(fx);
                let m = mask.value_typed_lane(fx, bits, i).load_scalar(fx);
                let sign = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, m, 0);
                let value = fx.bcx.ins().select(sign, y, x);
                tmp.place_typed_lane(fx, bits, i).to_ptr().store(fx, value, MemFlagsData::trusted());
            }
            let result = tmp.to_cvalue(fx);
            ret.write_cvalue(fx, result);
        }
