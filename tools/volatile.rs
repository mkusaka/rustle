        sym::volatile_copy_memory | sym::volatile_copy_nonoverlapping_memory
        | sym::volatile_set_memory
        | sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
            if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
                && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
                && fx.pointer_type == types::I64
                && (args.len() == 3 || (fx.layout_of(generic_args.type_at(0)).size.bytes() > 16
                    && (args.len() == 2 || ret.try_to_ptr().is_some()))) =>
        {
            // Ordinary memcpy/memmove/memset may omit or duplicate accesses,
            // including a move with equal pointers. Keep every byte access
            // observable and avoid any dependency on libc or compiler-builtins.
            let elem_size = fx.layout_of(generic_args.type_at(0)).size.bytes();
            if elem_size != 0 {
                let (dst, src, size) = if args.len() == 3 {
                    intrinsic_args!(fx, args => (dst, src, count); intrinsic);
                    let dst = dst.load_scalar(fx);
                    let src = src.load_scalar(fx);
                    let count = count.load_scalar(fx);
                    let size = fx.bcx.ins().imul_imm_u(count, elem_size.cast_signed());
                    (dst, src, size)
                } else {
                    // Large aggregates use indirect operands. Avoid a second
                    // stack allocation and handle overlap in the leaf below.
                    let ptr = codegen_operand(fx, &args[0].node).load_scalar(fx);
                    let size = fx.bcx.ins().iconst(fx.pointer_type, elem_size.cast_signed());
                    if args.len() == 1 {
                        (ret.to_ptr().get_addr(fx), ptr, size)
                    } else {
                        let (src, _) = codegen_operand(fx, &args[1].node).force_stack(fx);
                        (ptr, src.get_addr(fx), size)
                    }
                };
                let mut sig = Signature::new(fx.target_config.default_call_conv);
                for arg in [dst, src, size] {
                    sig.params.push(AbiParam::new(fx.bcx.func.dfg.value_type(arg)));
                }

                // x0 destination, x1 source (w1 fill byte), x2 byte count.
                // Walk backwards only when the start of dst overlaps src
                // at a positive offset. Both loops access each byte once.
                let mut code = vec![0xd503_245f_u32]; // bti c
                if intrinsic == sym::volatile_set_memory {
                    code.extend_from_slice(&[
                        0xb400_0082, // cbz x2, done
                        0x3800_1401, // fill: strb w1, [x0], #1
                        0xf100_0442, // subs x2, x2, #1
                        0x54ff_ffc1, // b.ne fill
                    ]);
                } else {
                    if intrinsic != sym::volatile_copy_nonoverlapping_memory {
                        code.extend_from_slice(&[
                            0xb400_0222, // cbz x2, done
                            0xeb01_001f, // cmp x0, x1
                            0x5400_0169, // b.ls forward
                            0xcb01_0003, // sub x3, x0, x1
                            0xeb02_007f, // cmp x3, x2
                            0x5400_0102, // b.hs forward
                            0x8b02_0021, // add x1, x1, x2
                            0x8b02_0000, // add x0, x0, x2
                            0x385f_fc23, // back: ldrb w3, [x1, #-1]!
                            0x381f_fc03, // strb w3, [x0, #-1]!
                            0xf100_0442, // subs x2, x2, #1
                            0x54ff_ffa1, // b.ne back
                            0xd65f_03c0, // ret
                        ]);
                    } else {
                        code.push(0xb400_00a2); // cbz x2, done
                    }
                    code.extend_from_slice(&[
                        0x3840_1423, // forward: ldrb w3, [x1], #1
                        0x3800_1403, // strb w3, [x0], #1
                        0xf100_0442, // subs x2, x2, #1
                        0x54ff_ffa1, // b.ne forward
                    ]);
                }
                code.push(0xd65f_03c0); // done: ret
                let bytes: Vec<_> = code.into_iter().flat_map(u32::to_le_bytes).collect();
                let id = fx.module.declare_anonymous_function(&sig).unwrap();
                fx.module.define_function_bytes(id, 4, &bytes, &[]).unwrap();
                let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
                fx.bcx.ins().call(callee, &[dst, src, size]);
            }
        }
        sym::volatile_copy_memory | sym::volatile_copy_nonoverlapping_memory
        | sym::volatile_set_memory
            if crate::rustle_linux_rv64(&fx.tcx.sess.opts.target_triple.to_string()) =>
        {
            let size = fx.layout_of(generic_args.type_at(0)).size.bytes();
            if size != 0 {
                intrinsic_args!(fx, args => (dst, src, count); intrinsic);
                let dst = dst.load_scalar(fx);
                let src = src.load_scalar(fx);
                let count = count.load_scalar(fx);
                let bytes = fx.bcx.ins().imul_imm_u(count, size.cast_signed());
                let fill = intrinsic == sym::volatile_set_memory;
                let src = if fill { fx.bcx.ins().uextend(types::I64, src) } else { src };
                // RV64I leaf: a0 = destination, a1 = source or fill byte,
                // a2 = byte count. Branch around every access at zero.
                // Only memmove can alias. Walk downwards if dst > src.
                let set = [
                    0x00060a63, // beqz a2, done
                    0x00b50023, // repeat: sb a1, 0(a0)
                    0x00150513, // addi a0, a0, 1
                    0xfff60613, // addi a2, a2, -1
                    0xfe061ae3, // bnez a2, repeat
                    0x00008067, // done: ret
                ];
                let code: &[u32] = match intrinsic {
                    sym::volatile_set_memory => &set,
                    sym::volatile_copy_nonoverlapping_memory => &RUSTLE_RV64_MOVE[11..],
                    _ => &RUSTLE_RV64_MOVE,
                };
                rustle_rv64_volatile_call(fx, code, &[dst, src, bytes]);
            }
        }
        sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
            if crate::rustle_linux_rv64(&fx.tcx.sess.opts.target_triple.to_string())
                && fx.layout_of(generic_args.type_at(0)).size.bytes() > 16 =>
        {
            let layout = fx.layout_of(generic_args.type_at(0));
            let size = fx.bcx.ins().iconst(types::I64, layout.size.bytes() as i64);
            let addr = codegen_operand(fx, &args[0].node).load_scalar(fx);
            // Copy directly to the result place for memory-backed values.
            // Use the overlapping entry also for a destination inside the
            // source, so the store observes all bytes of the original value.
            if matches!(intrinsic, sym::volatile_load | sym::unaligned_volatile_load) {
                if let Some(ptr) = ret.try_to_ptr() {
                    let dst = ptr.get_addr(fx);
                    rustle_rv64_volatile_call(fx, &RUSTLE_RV64_MOVE, &[dst, addr, size]);
                } else {
                    let slot = CPlace::new_stack_slot(fx, layout);
                    let dst = slot.to_ptr().get_addr(fx);
                    rustle_rv64_volatile_call(fx, &RUSTLE_RV64_MOVE, &[dst, addr, size]);
                    let value = slot.to_cvalue(fx);
                    ret.write_cvalue(fx, value);
                }
            } else {
                let src = codegen_operand(fx, &args[1].node).force_stack(fx).0.get_addr(fx);
                rustle_rv64_volatile_call(fx, &RUSTLE_RV64_MOVE, &[addr, src, size]);
            }
        }
        sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
            if crate::rustle_linux_rv64(&fx.tcx.sess.opts.target_triple.to_string())
                && (1..=16).contains(&fx.layout_of(generic_args.type_at(0)).size.bytes()) =>
        {
            // A private leaf copies between the volatile address and a fresh
            // stack slot. The opaque call keeps even a discarded read and
            // prevents Cranelift from folding two observations into one.
            let layout = fx.layout_of(generic_args.type_at(0));
            let slot = CPlace::new_stack_slot(fx, layout);
            let temp = slot.to_ptr().get_addr(fx);
            let addr = codegen_operand(fx, &args[0].node).load_scalar(fx);
            let load = matches!(intrinsic, sym::volatile_load | sym::unaligned_volatile_load);
            let inputs = if load {
                [temp, addr]
            } else {
                let value = codegen_operand(fx, &args[1].node);
                slot.write_cvalue(fx, value);
                [addr, temp]
            };

            // RV64I loads and stores use the same funct3 for each width.
            // Do not assume the execution environment handles misalignment.
            let width = if matches!(intrinsic, sym::unaligned_volatile_load | sym::unaligned_volatile_store) {
                1
            } else {
                layout.align.bytes().min(8) as u32
            };
            let mut code = Vec::new();
            let tag = width.trailing_zeros() << 12;
            for offset in (0..layout.size.bytes() as u32).step_by(width as usize) {
                code.push(0x0005_8283 | tag | (offset << 20)); // l{b,h,w,d} t0, offset(a1)
                code.push(0x0055_0023 | tag | (offset << 7));  // s{b,h,w,d} t0, offset(a0)
            }
            code.push(0x0000_8067); // ret
            rustle_rv64_volatile_call(fx, &code, &inputs);
            if load {
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
            }
        }
        sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
            if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
                && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
                && fx.pointer_type == types::I64
                && !crate::rustle_softfloat(fx.tcx.sess)
                && matches!(generic_args.type_at(0).kind(),
                    ty::Float(_) | ty::Int(_) | ty::Uint(_) | ty::Bool | ty::Char
                    | ty::FnPtr(..) | ty::RawPtr(..) | ty::Ref(..))
                // References and raw pointers with metadata use two words.
                && fx.clif_type(generic_args.type_at(0)).is_some() =>
        {
            // Ordinary CLIF memory operations can be eliminated or folded.
            // An opaque call keeps even a discarded volatile read observable.
            // AAPCS64 uses x0 for the address. Pass a single byte through
            // w1/w0 and larger scalars through v0. Reinterpret the bits
            // without conversion so i128 uses one Q-register transfer.
            let layout = fx.layout_of(generic_args.type_at(0));
            let rust_ty = fx.clif_type(layout.ty).unwrap();
            let ty = match rust_ty {
                types::I16 => types::F16,
                types::I32 => types::F32,
                types::I64 => types::F64,
                types::I128 => types::F128,
                _ => rust_ty,
            };
            let load = matches!(intrinsic, sym::volatile_load | sym::unaligned_volatile_load);
            let unaligned = matches!(intrinsic, sym::unaligned_volatile_load | sym::unaligned_volatile_store);
            let mut sig = Signature::new(fx.target_config.default_call_conv);
            sig.params.push(AbiParam::new(fx.pointer_type));
            let mut inputs = vec![codegen_operand(fx, &args[0].node).load_scalar(fx)];
            if load {
                sig.returns.push(AbiParam::new(ty));
            } else {
                sig.params.push(AbiParam::new(ty));
                let value = codegen_operand(fx, &args[1].node).load_scalar(fx);
                inputs.push(if ty == rust_ty { value } else { codegen_bitcast(fx, ty, value) });
            }
            let mut code = vec![0xd503_245f_u32]; // bti c
            if ty == types::I8 {
                // ldrb w0, [x0] or strb w1, [x0]
                code.push(if load { 0x3940_0000 } else { 0x3900_0001 });
            } else if unaligned && Pointer::rustle_strict_scalar(fx, ty, MemFlagsData::new()) {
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
                let result = if ty == rust_ty { result } else { codegen_bitcast(fx, rust_ty, result) };
                ret.write_cvalue(fx, CValue::by_val(result, layout));
            }
        }
        sym::volatile_load | sym::unaligned_volatile_load
        | sym::volatile_store | sym::unaligned_volatile_store
            if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
                && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
                && fx.pointer_type == types::I64
                && (1..=16).contains(&fx.layout_of(generic_args.type_at(0)).size.bytes()) =>
        {
            // For soft-float scalars and small aggregates, use a private
            // stack slot so the leaf signature needs only two addresses.
            let layout = fx.layout_of(generic_args.type_at(0));
            let slot = CPlace::new_stack_slot(fx, layout);
            let temp = slot.to_ptr().get_addr(fx);
            let addr = codegen_operand(fx, &args[0].node).load_scalar(fx);
            let load = matches!(intrinsic, sym::volatile_load | sym::unaligned_volatile_load);
            let inputs = if load {
                [temp, addr]
            } else {
                let value = codegen_operand(fx, &args[1].node);
                slot.write_cvalue(fx, value);
                [addr, temp]
            };

            // AArch64 unsigned-offset LDR/STR scale the immediate by the
            // transfer width. Use only integer registers, up to one word.
            let width = if matches!(intrinsic, sym::unaligned_volatile_load | sym::unaligned_volatile_store) {
                1
            } else {
                layout.align.bytes().min(8) as u32
            };
            let tag = width.trailing_zeros() << 30;
            let mut code = vec![0xd503_245f_u32]; // bti c
            for i in 0..layout.size.bytes() as u32 / width {
                code.push(0x3940_0022 | tag | (i << 10)); // ldr[b/h] w2/x2, [x1, #offset]
                code.push(0x3900_0002 | tag | (i << 10)); // str[b/h] w2/x2, [x0, #offset]
            }
            code.push(0xd65f_03c0); // ret
            let bytes: Vec<_> = code.into_iter().flat_map(u32::to_le_bytes).collect();
            let mut sig = Signature::new(fx.target_config.default_call_conv);
            sig.params.push(AbiParam::new(fx.pointer_type));
            sig.params.push(AbiParam::new(fx.pointer_type));
            let id = fx.module.declare_anonymous_function(&sig).unwrap();
            fx.module.define_function_bytes(id, 4, &bytes, &[]).unwrap();
            let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
            fx.bcx.ins().call(callee, &inputs);
            if load {
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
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
