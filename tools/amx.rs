        "llvm.x86.ldtilecfg" | "llvm.x86.sttilecfg" | "llvm.x86.tilerelease"
        | "llvm.x86.tilezero" | "llvm.x86.tileloadd64" | "llvm.x86.tileloaddt164"
        | "llvm.x86.tileloaddrs64" | "llvm.x86.tileloaddrst164" | "llvm.x86.tilestored64"
        | "llvm.x86.tdpbf16ps" | "llvm.x86.tdpfp16ps"
        | "llvm.x86.tdpbuud" | "llvm.x86.tdpbusd" | "llvm.x86.tdpbsud" | "llvm.x86.tdpbssd"
        | "llvm.x86.tcmmimfp16ps" | "llvm.x86.tcmmrlfp16ps"
        | "llvm.x86.tdpbf8ps" | "llvm.x86.tdpbhf8ps" | "llvm.x86.tdphbf8ps" | "llvm.x86.tdphf8ps"
        | "llvm.x86.tcvtrowd2ps" | "llvm.x86.tcvtrowd2psi"
        | "llvm.x86.tcvtrowps2phh" | "llvm.x86.tcvtrowps2phhi"
        | "llvm.x86.tcvtrowps2phl" | "llvm.x86.tcvtrowps2phli"
        | "llvm.x86.tcvtrowps2bf16h" | "llvm.x86.tcvtrowps2bf16hi"
        | "llvm.x86.tcvtrowps2bf16l" | "llvm.x86.tcvtrowps2bf16li"
        | "llvm.x86.tilemovrow" | "llvm.x86.tilemovrowi" => {
            use X86InlineAsmReg as Reg;
            let op = intrinsic.strip_prefix("llvm.x86.").unwrap();
            let input = |r, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
            };
            let mut ops = Vec::new();
            let mut result = None;
            let mut tiles = [0u8; 3];
            let count = match op {
                "ldtilecfg" | "sttilecfg" | "tilerelease" => 0,
                s if s.starts_with("tdp") || s.starts_with("tcmm") => 3,
                _ => 1,
            };
            for i in 0..count {
                tiles[i] = control(fx, &args[i].node).filter(|v| *v < 8).unwrap_or_else(|| {
                    fx.tcx.dcx().span_fatal(span, "AMX requires a constant tile register in 0..8")
                });
            }
            let [d, a, b] = tiles;
            // Newer AMX extensions are encoded directly for older GNU assemblers.
            let asm = match op {
                "tilerelease" => op.to_owned(),
                "ldtilecfg" | "sttilecfg" => {
                    ops.push(input(Reg::ax, codegen_operand(fx, &args[0].node).load_scalar(fx)));
                    format!("{op} [rax]")
                }
                "tilezero" => format!("tilezero tmm{d}"),
                s if s.ends_with("64") => {
                    ops.push(input(Reg::ax, codegen_operand(fx, &args[1].node).load_scalar(fx)));
                    ops.push(input(Reg::dx, codegen_operand(fx, &args[2].node).load_scalar(fx)));
                    match op {
                        "tilestored64" => format!("tilestored [rax+rdx], tmm{d}"),
                        "tileloaddrs64" | "tileloaddrst164" => {
                            let vex = if op == "tileloaddrs64" { 0x7b } else { 0x79 };
                            format!(".byte 0xc4,0xe2,{vex},0x4a,{},0x10", 4 + d * 8)
                        }
                        _ => format!("{} tmm{d}, [rax+rdx]", op.strip_suffix("64").unwrap()),
                    }
                }
                s if count == 3 => {
                    if d == a || d == b || a == b {
                        fx.tcx.dcx().span_fatal(span, "AMX dot products require distinct tile registers");
                    }
                    let pp = match s {
                        "tdpbf8ps" => Some(0),
                        "tdphf8ps" => Some(1),
                        "tdphbf8ps" => Some(2),
                        "tdpbhf8ps" => Some(3),
                        _ => None,
                    };
                    if let Some(pp) = pp {
                        format!(".byte 0xc4,0xe5,{},0xfd,{}", 0x78 - 8*b + pp, 0xc0 + 8*d + a)
                    } else {
                        format!("{s} tmm{d}, tmm{a}, tmm{b}")
                    }
                }
                _ => {
                    let slot = CPlace::new_stack_slot(fx, ret.layout());
                    ops.push(input(Reg::cx, slot.to_ptr().get_addr(fx)));
                    result = Some(slot);
                    // EVEX fields for ZMM0, TMMd and either EAX or imm8.
                    let (prefix, opcode, imm_prefix, imm_opcode) = match op.trim_end_matches('i') {
                        "tcvtrowd2ps" => (0x7e, 0x4a, 0x7e, 7),
                        "tcvtrowps2phh" => (0x7c, 0x6d, 0x7c, 7),
                        "tcvtrowps2phl" => (0x7d, 0x6d, 0x7f, 0x77),
                        "tcvtrowps2bf16h" => (0x7f, 0x6d, 0x7f, 7),
                        "tcvtrowps2bf16l" => (0x7e, 0x6d, 0x7e, 0x77),
                        "tilemovrow" => (0x7d, 0x4a, 0x7d, 7),
                        _ => unreachable!(),
                    };
                    let bytes = if op.ends_with('i') {
                        let Some(row) = control(fx, &args[1].node) else {
                            fx.tcx.dcx().span_fatal(span, "AMX requires a constant row");
                        };
                        format!("0xf3,{imm_prefix},0x48,{imm_opcode},{},{row}", 0xc0 + d)
                    } else {
                        ops.push(input(Reg::ax, codegen_operand(fx, &args[1].node).load_scalar(fx)));
                        format!("0xf2,{prefix},0x48,{opcode},{}", 0xc0 + d)
                    };
                    format!(".byte 0x62,{bytes}\nvmovups [rcx], zmm0")
                }
            };
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.into())], &ops, InlineAsmOptions::NOSTACK,
            );
            if let Some(slot) = result {
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
            }
        }
