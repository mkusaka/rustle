        "llvm.x86.tilezero.internal" | "llvm.x86.tilestored64.internal"
        | "llvm.x86.tileloadd64.internal" | "llvm.x86.tileloaddt164.internal"
        | "llvm.x86.tileloaddrs64.internal" | "llvm.x86.tileloaddrst164.internal"
        | "llvm.x86.tdpbuud.internal" | "llvm.x86.tdpbusd.internal"
        | "llvm.x86.tdpbsud.internal" | "llvm.x86.tdpbssd.internal"
        | "llvm.x86.tdpbf16ps.internal" | "llvm.x86.tdpfp16ps.internal"
        | "llvm.x86.tcmmimfp16ps.internal" | "llvm.x86.tcmmrlfp16ps.internal"
        | "llvm.x86.tdpbf8ps.internal" | "llvm.x86.tdpbhf8ps.internal"
        | "llvm.x86.tdphbf8ps.internal" | "llvm.x86.tdphf8ps.internal"
        | "llvm.x86.tcvtrowd2ps.internal" | "llvm.x86.tcvtrowps2phh.internal"
        | "llvm.x86.tcvtrowps2phl.internal" | "llvm.x86.tcvtrowps2bf16h.internal"
        | "llvm.x86.tcvtrowps2bf16l.internal" | "llvm.x86.tilemovrow.internal" => {
            use X86InlineAsmReg as Reg;
            let op = intrinsic.split('.').nth(2).unwrap();
            let dot = op.starts_with("tdp") || op.starts_with("tcmm");
            let row = op.starts_with("tcvtrow") || op == "tilemovrow";
            let store = op == "tilestored64";
            let input = |r, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
            };

            // By-value stdarch tiles are 1024-byte vectors independent of
            // named TMM registers. Give each operation a fresh palette-1
            // configuration. The tile image always has a 64-byte row pitch.
            let cfg = fx.create_stack_slot(64, 64).get_addr(fx);
            let flags = MemFlagsData::trusted();
            let zero = fx.bcx.ins().iconst(types::I64, 0);
            for offset in (0..64).step_by(8) {
                fx.bcx.ins().store(flags, zero, cfg, offset);
            }
            let palette = fx.bcx.ins().iconst(types::I8, 1);
            fx.bcx.ins().store(flags, palette, cfg, 0);
            let m = codegen_operand(fx, &args[0].node).load_scalar(fx);
            let m = fx.bcx.ins().ireduce(types::I8, m);
            let n = codegen_operand(fx, &args[1].node).load_scalar(fx);
            fx.bcx.ins().store(flags, n, cfg, 16);
            fx.bcx.ins().store(flags, m, cfg, 48);
            if dot {
                // D[m,n] += A[m,k] * B[k/4,n]. Column counts are bytes,
                // and each four-byte group occupies one row in B.
                let k = codegen_operand(fx, &args[2].node).load_scalar(fx);
                let rows = fx.bcx.ins().ushr_imm_u(k, 2);
                let rows = fx.bcx.ins().ireduce(types::I8, rows);
                fx.bcx.ins().store(flags, k, cfg, 18);
                fx.bcx.ins().store(flags, n, cfg, 20);
                fx.bcx.ins().store(flags, m, cfg, 49);
                fx.bcx.ins().store(flags, rows, cfg, 50);
            }
            let mut operands = vec![input(Reg::si, cfg)];
            let result = (!store).then(|| CPlace::new_stack_slot(fx, ret.layout()));
            if let Some(slot) = result {
                operands.push(input(Reg::di, slot.to_ptr().get_addr(fx)));
            }
            let mut asm = String::from("ldtilecfg [rsi]\nmov r9d, 64\n");
            if dot {
                for (i, (reg, addr)) in [(Reg::ax, "rax"), (Reg::dx, "rdx"), (Reg::cx, "rcx")]
                    .into_iter().enumerate()
                {
                    let tile = codegen_operand(fx, &args[i + 3].node);
                    operands.push(input(reg, tile.force_stack(fx).0.get_addr(fx)));
                    asm.push_str(&format!("tileloadd tmm{i}, [{addr}+r9]\n"));
                }
                let pp = match op {
                    "tdpbf8ps" => Some(0),
                    "tdphf8ps" => Some(1),
                    "tdphbf8ps" => Some(2),
                    "tdpbhf8ps" => Some(3),
                    _ => None,
                };
                if let Some(pp) = pp {
                    asm.push_str(&format!(".byte 0xc4,0xe5,{},0xfd,0xc1\n", 0x68 + pp));
                } else {
                    asm.push_str(&format!("{op} tmm0, tmm1, tmm2\n"));
                }
            } else if row {
                let tile = codegen_operand(fx, &args[2].node);
                operands.push(input(Reg::dx, tile.force_stack(fx).0.get_addr(fx)));
                operands.push(input(Reg::ax, codegen_operand(fx, &args[3].node).load_scalar(fx)));
                let (prefix, opcode) = match op {
                    "tcvtrowd2ps" => (0x7e, 0x4a),
                    "tcvtrowps2phh" => (0x7c, 0x6d),
                    "tcvtrowps2phl" => (0x7d, 0x6d),
                    "tcvtrowps2bf16h" => (0x7f, 0x6d),
                    "tcvtrowps2bf16l" => (0x7e, 0x6d),
                    "tilemovrow" => (0x7d, 0x4a),
                    _ => unreachable!(),
                };
                asm.push_str(&format!(
                    "tileloadd tmm0, [rdx+r9]\n.byte 0x62,0xf2,{prefix},0x48,{opcode},0xc0\nvmovups [rdi], zmm0\n"
                ));
            } else if op == "tilezero" {
                asm.push_str("tilezero tmm0\n");
            } else {
                operands.push(input(Reg::ax, codegen_operand(fx, &args[2].node).load_scalar(fx)));
                operands.push(input(Reg::dx, codegen_operand(fx, &args[3].node).load_scalar(fx)));
                if store {
                    let tile = codegen_operand(fx, &args[4].node);
                    operands.push(input(Reg::cx, tile.force_stack(fx).0.get_addr(fx)));
                    asm.push_str("tileloadd tmm0, [rcx+r9]\ntilestored [rax+rdx], tmm0\n");
                } else {
                    asm.push_str(match op {
                        "tileloadd64" => "tileloadd tmm0, [rax+rdx]\n",
                        "tileloaddt164" => "tileloaddt1 tmm0, [rax+rdx]\n",
                        "tileloaddrs64" => ".byte 0xc4,0xe2,0x7b,0x4a,4,0x10\n",
                        "tileloaddrst164" => ".byte 0xc4,0xe2,0x79,0x4a,4,0x10\n",
                        _ => unreachable!(),
                    });
                }
            }
            if !store && !row {
                // TILESTORED only touches active bytes. Initialize the rest
                // of the by-value vector before exposing it to Rust code.
                asm.push_str("mov r8, rdi\nxor eax, eax\nmov ecx, 128\nrep stosq\ntilestored [r8+r9], tmm0\n");
            }
            asm.push_str("tilerelease");
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands, InlineAsmOptions::NOSTACK,
            );
            if let Some(slot) = result {
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
            }
        }
