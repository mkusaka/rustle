        "llvm.x86.loadiwkey" | "llvm.x86.encodekey128" | "llvm.x86.encodekey256"
        | "llvm.x86.aesenc128kl" | "llvm.x86.aesdec128kl"
        | "llvm.x86.aesenc256kl" | "llvm.x86.aesdec256kl"
        | "llvm.x86.aesencwide128kl" | "llvm.x86.aesdecwide128kl"
        | "llvm.x86.aesencwide256kl" | "llvm.x86.aesdecwide256kl" => {
            use X86InlineAsmReg as Reg;
            let op = intrinsic.strip_prefix("llvm.x86.").unwrap();
            let input = |r, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
            };
            let load = op == "loadiwkey";
            let encode = op.starts_with("encodekey");
            let wide = op.contains("wide");
            let scalar = if load { 3 } else if encode || wide { 0 } else { 1 };
            let mut ops = Vec::new();
            let mut asm = String::new();
            let mut reg = 0;
            for (i, arg) in args.iter().enumerate() {
                let value = codegen_operand(fx, &arg.node);
                if i == scalar {
                    ops.push(input(Reg::ax, value.load_scalar(fx)));
                } else {
                    let xmm = [Reg::xmm0, Reg::xmm1, Reg::xmm2, Reg::xmm3,
                               Reg::xmm4, Reg::xmm5, Reg::xmm6, Reg::xmm7][reg];
                    ops.push(input(xmm, value.load_scalar(fx)));
                    reg += 1;
                }
            }
            // stdarch models the implicit results as repr(C, packed).
            // The status byte or control word precedes the vector outputs.
            let slot = (!load).then(|| CPlace::new_stack_slot(fx, ret.layout()));
            if let Some(slot) = slot {
                ops.push(input(Reg::cx, slot.to_ptr().get_addr(fx)));
                let (offset, count) = if encode {
                    asm.push_str(&format!("{op} eax, eax\nmov [rcx], eax\n"));
                    (4, if op == "encodekey128" { 6 } else { 7 })
                } else {
                    let dst = if wide { "" } else { "xmm0, " };
                    asm.push_str(&format!("{op} {dst}[rax]\nsetz byte ptr [rcx]\n"));
                    (1, if wide { 8 } else { 1 })
                };
                assert_eq!(slot.layout().size.bytes(), offset + count * 16);
                for n in 0..count {
                    asm.push_str(&format!("movdqu [rcx+{}], xmm{n}\n", offset + 16 * n));
                }
            } else {
                asm.push_str("loadiwkey xmm1, xmm2");
            }
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.into())], &ops, InlineAsmOptions::NOSTACK,
            );
            if let Some(slot) = slot {
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
            }
        }
