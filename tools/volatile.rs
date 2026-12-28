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
            if size != 0 {
                let mut operands = Vec::new();
                let mut result = None;
                let asm = if args.len() == 3 {
                    intrinsic_args!(fx, args => (dst, src, count); intrinsic);
                    let count = count.load_scalar(fx);
                    let bytes = fx.bcx.ins().imul_imm_u(count, size.cast_signed());
                    operands.push(input(Reg::cx, bytes));
                    operands.push(input(Reg::di, dst.load_scalar(fx)));
                    if intrinsic == sym::volatile_set_memory {
                        operands.push(input(Reg::ax, src.load_scalar(fx)));
                        "rep stosb"
                    } else {
                        operands.push(input(Reg::si, src.load_scalar(fx)));
                        if intrinsic == sym::volatile_copy_nonoverlapping_memory {
                            "rep movsb"
                        } else {
                            // Copy backwards when dst is above src, without
                            // changing the direction flag. A zero count must
                            // not access either address.
                            "test rcx, rcx\njz 4f\ncmp rdi, rsi\njbe 3f\n\
                             2:\nmov al, [rsi+rcx-1]\nmov [rdi+rcx-1], al\ndec rcx\njnz 2b\njmp 4f\n\
                             3:\nrep movsb\n4:"
                        }
                    }
                } else {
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
                    match size {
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
