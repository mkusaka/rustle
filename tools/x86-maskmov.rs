        "llvm.x86.avx.maskload.ps" | "llvm.x86.avx.maskload.ps.256"
        | "llvm.x86.avx.maskload.pd" | "llvm.x86.avx.maskload.pd.256"
        | "llvm.x86.avx.maskstore.ps" | "llvm.x86.avx.maskstore.ps.256"
        | "llvm.x86.avx.maskstore.pd" | "llvm.x86.avx.maskstore.pd.256"
        | "llvm.x86.avx2.maskload.d" | "llvm.x86.avx2.maskload.d.256"
        | "llvm.x86.avx2.maskload.q" | "llvm.x86.avx2.maskload.q.256"
        | "llvm.x86.avx2.maskstore.d" | "llvm.x86.avx2.maskstore.d.256"
        | "llvm.x86.avx2.maskstore.q" | "llvm.x86.avx2.maskstore.q.256" => {
            use X86InlineAsmReg as Reg;
            let store = intrinsic.contains(".maskstore.");
            let wide = intrinsic.ends_with(".256");
            let integer = intrinsic.starts_with("llvm.x86.avx2.");
            let (op, bits) = if intrinsic.contains(".ps") {
                ("vmaskmovps", 32)
            } else if intrinsic.contains(".pd") {
                ("vmaskmovpd", 64)
            } else if intrinsic.contains(".q") {
                ("vpmaskmovq", 64)
            } else {
                ("vpmaskmovd", 32)
            };
            let valid = |ty: Ty<'tcx>, mask: bool| {
                if !ty.is_simd() { return false; }
                let (lanes, element) = ty.simd_size_and_type(fx.tcx);
                let t = &fx.tcx.types;
                lanes == (if wide { 256 } else { 128 }) / bits && match (mask || integer, bits) {
                    (true, 32) => element == t.i32 || element == t.u32,
                    (true, 64) => element == t.i64 || element == t.u64,
                    (false, 32) => element == t.f32,
                    (false, 64) => element == t.f64,
                    _ => unreachable!(),
                }
            };
            let arg = |i: usize| fx.monomorphize(args[i].node.ty(fx.mir, fx.tcx));
            let result = ret.layout().ty;
            if args.len() != (if store { 3 } else { 2 })
                || !matches!(arg(0).kind(), rustc_middle::ty::RawPtr(..))
                || fx.clif_type(arg(0)) != Some(types::I64)
                || !valid(arg(1), true)
                || (store && (result != fx.tcx.types.unit || !valid(arg(2), false)))
                || (!store && !valid(result, false))
            {
                fx.tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"));
            }
            let feature = if integer { "avx2" } else { "avx" };
            if !fx.tcx.asm_target_features(fx.instance.def_id()).contains(&Symbol::intern(feature)) {
                fx.tcx.dcx().span_fatal(span, format!("{intrinsic} requires target feature {feature}"));
            }
            let ptr = codegen_operand(fx, &args[0].node).load_scalar(fx);
            let mask = codegen_operand(fx, &args[1].node).force_stack(fx).0.get_addr(fx);
            let reg = if wide { "ymm" } else { "xmm" };
            // Only the masked instruction may touch the user's pointer.
            // Each mask lane contributes its sign bit. Disabled loads read as
            // zero and disabled stores leave the original bytes untouched.
            let (slot, data, body) = if store {
                let data = codegen_operand(fx, &args[2].node).force_stack(fx).0.get_addr(fx);
                (None, data, format!("vmovups {reg}0, [rcx]\n{op} [rax], {reg}1, {reg}0"))
            } else {
                let slot = CPlace::new_stack_slot(fx, ret.layout());
                let data = slot.to_ptr().get_addr(fx);
                (Some(slot), data, format!("{op} {reg}0, {reg}1, [rax]\nvmovups [rcx], {reg}0"))
            };
            let input = |reg, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(reg)), value,
            };
            let asm = format!("vmovups {reg}1, [rdx]\n{body}");
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.into())],
                &[input(Reg::ax, ptr), input(Reg::dx, mask), input(Reg::cx, data)],
                InlineAsmOptions::NOSTACK,
            );
            if let Some(slot) = slot {
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
            }
        }
