        sym::black_box if rustle_x64(fx) => {
            // Rustle black_box must hide the identity from value numbering.
            intrinsic_args!(fx, args => (value); intrinsic);
            let layout = value.layout();
            let slot = CPlace::new_stack_slot(fx, layout);
            slot.write_cvalue(fx, value);
            let addr = slot.to_ptr().get_addr(fx);
            if matches!(layout.ty.kind(), ty::Int(_) | ty::Uint(_) | ty::Bool | ty::Char | ty::Float(_))
                && layout.size.bits() <= 64
            {
                // A non-elidable load of private, naturally aligned storage
                // keeps the scalar path in the caller. It never accesses any
                // pointer or memory supplied by the program.
                let bits = Type::int(layout.size.bits() as u16).unwrap();
                let data = fx.bcx.ins().atomic_load(bits, MemFlagsData::trusted(), addr);
                let ty = fx.clif_type(layout.ty).unwrap();
                let data = if bits == ty { data } else { codegen_bitcast(fx, ty, data) };
                ret.write_cvalue(fx, CValue::by_val(data, layout));
            } else {
                // Let the address escape across an opaque call for pointers,
                // aggregates and ZSTs. The wrapper never reads any padding.
                use rustc_ast::ast::{InlineAsmOptions, InlineAsmTemplatePiece};
                use rustc_target::asm::{InlineAsmReg, InlineAsmRegOrRegClass, X86InlineAsmReg};
                use crate::inline_asm::{CInlineAsmOperand, codegen_inline_asm_inner};
                codegen_inline_asm_inner(
                    fx, &[InlineAsmTemplatePiece::String(String::new().into())],
                    &[CInlineAsmOperand::In {
                        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)),
                        value: addr,
                    }],
                    InlineAsmOptions::NOSTACK,
                );
                let value = slot.to_cvalue(fx);
                ret.write_cvalue(fx, value);
            }
        }
