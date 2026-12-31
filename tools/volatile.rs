        sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
            if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
                && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
                && fx.pointer_type == types::I64
                && !crate::rustle_softfloat(fx.tcx.sess)
                && generic_args.type_at(0).is_floating_point() =>
        {
            // Ordinary CLIF memory operations can be eliminated or folded.
            // An opaque call keeps even a discarded volatile read observable.
            // AAPCS64 uses x0 for the address and v0 for the scalar.
            let layout = fx.layout_of(generic_args.type_at(0));
            let ty = fx.clif_type(layout.ty).unwrap();
            let load = matches!(intrinsic, sym::volatile_load | sym::unaligned_volatile_load);
            let unaligned = matches!(intrinsic, sym::unaligned_volatile_load | sym::unaligned_volatile_store);
            let mut sig = Signature::new(fx.target_config.default_call_conv);
            sig.params.push(AbiParam::new(fx.pointer_type));
            let mut inputs = vec![codegen_operand(fx, &args[0].node).load_scalar(fx)];
            if load {
                sig.returns.push(AbiParam::new(ty));
            } else {
                sig.params.push(AbiParam::new(ty));
                inputs.push(codegen_operand(fx, &args[1].node).load_scalar(fx));
            }
            let mut code = vec![0xd503_245f_u32]; // bti c
            if unaligned && Pointer::rustle_strict_scalar(fx, ty, MemFlagsData::new()) {
                // Explicitly unaligned accesses on strict-alignment targets
                // transfer each byte exactly once in address order.
                for i in 0..ty.bytes() {
                    if load {
                        code.push(0x3940_0009 | (i << 10)); // ldrb w9, [x0, #i]
                        code.push(0x4e01_1d20 | (i << 17)); // ins v0.b[i], w9
                    } else {
                        code.push(0x0e01_3c09 | (i << 17)); // umov w9, v0.b[i]
                        code.push(0x3900_0009 | (i << 10)); // strb w9, [x0, #i]
                    }
                }
            } else {
                let store = match ty {
                    types::F16 => 0x7d00_0000,  // str h0, [x0]
                    types::F32 => 0xbd00_0000,  // str s0, [x0]
                    types::F64 => 0xfd00_0000,  // str d0, [x0]
                    types::F128 => 0x3d80_0000, // str q0, [x0]
                    _ => unreachable!(),
                };
                code.push(if load { store | 0x0040_0000 } else { store });
            }
            code.push(0xd65f_03c0); // ret
            let bytes: Vec<_> = code.into_iter().flat_map(u32::to_le_bytes).collect();
            let id = fx.module.declare_anonymous_function(&sig).unwrap();
            fx.module.define_function_bytes(id, 4, &bytes, &[]).unwrap();
            let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
            let call = fx.bcx.ins().call(callee, &inputs);
            if load {
                let result = fx.bcx.inst_results(call)[0];
                ret.write_cvalue(fx, CValue::by_val(result, layout));
            }
        }
        sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
        | sym::volatile_copy_memory | sym::volatile_copy_nonoverlapping_memory
        | sym::volatile_set_memory
            if fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
                && fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
                && fx.pointer_type == types::I64 =>
        {
            // Rustle volatile accesses must survive DCE and redundant
            // store elimination. Ordinary Cranelift loads and stores do not.
            use rustc_ast::ast::{InlineAsmOptions, InlineAsmTemplatePiece};
            use rustc_target::asm::{InlineAsmReg, InlineAsmRegOrRegClass, X86InlineAsmReg as Reg};
            use crate::inline_asm::{CInlineAsmOperand, codegen_inline_asm_inner};

            let layout = fx.layout_of(generic_args.type_at(0));
            let size = layout.size.bytes();
            let input = |r, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
            };
            if size != 0 && args.len() == 3 {
                intrinsic_args!(fx, args => (dst, src, count); intrinsic);
                let count = count.load_scalar(fx);
                let bytes = fx.bcx.ins().imul_imm_u(count, size.cast_signed());
                let dst = dst.load_scalar(fx);
                let src = src.load_scalar(fx);
                let op = match intrinsic {
                    sym::volatile_set_memory => RustleMemory::Fill,
                    sym::volatile_copy_nonoverlapping_memory => RustleMemory::Copy,
                    _ => RustleMemory::Move,
                };
                rustle_memory_bytes(fx, op, dst, src, bytes);
            } else if size != 0 {
                let mut operands = Vec::new();
                let mut result = None;
                let slot = CPlace::new_stack_slot(fx, layout);
                let scratch = slot.to_ptr().get_addr(fx);
                if matches!(intrinsic, sym::volatile_load | sym::unaligned_volatile_load) {
                    intrinsic_args!(fx, args => (src); intrinsic);
                    operands.push(input(Reg::si, src.load_scalar(fx)));
                    operands.push(input(Reg::di, scratch));
                    result = Some(slot);
                } else {
                    intrinsic_args!(fx, args => (dst, val); intrinsic);
                    // Snapshot the entire value before the external
                    // write, even when the caller passed an aggregate.
                    slot.write_cvalue(fx, val);
                    operands.push(input(Reg::si, scratch));
                    operands.push(input(Reg::di, dst.load_scalar(fx)));
                }
                // Preserve the access width of ordinary MMIO registers.
                // MOVDQU also accepts unaligned 16-byte values.
                let asm = match size {
                    1 => "mov al, [rsi]\nmov [rdi], al",
                    2 => "mov ax, [rsi]\nmov [rdi], ax",
                    4 => "mov eax, [rsi]\nmov [rdi], eax",
                    8 => "mov rax, [rsi]\nmov [rdi], rax",
                    16 => "movdqu xmm0, [rsi]\nmovdqu [rdi], xmm0",
                    _ => {
                        let count = fx.bcx.ins().iconst(types::I64, size.cast_signed());
                        operands.push(input(Reg::cx, count));
                        "rep movsb"
                    }
                };
                codegen_inline_asm_inner(
                    fx, &[InlineAsmTemplatePiece::String(asm.to_owned().into())],
                    &operands, InlineAsmOptions::NOSTACK,
                );
                if let Some(slot) = result {
                    let value = slot.to_cvalue(fx);
                    ret.write_cvalue(fx, value);
                }
            }
        }
