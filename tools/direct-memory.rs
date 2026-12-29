// Byte transfers shared by Rust's volatile intrinsics and the direct
// opaque-pointer LLVM declarations. Keep a zero-length transfer a no-op
// even for null or unaligned pointers, without passing either to libc.
enum RustleMemory {
    Fill,
    Copy,
    Move,
}

fn rustle_memory_bytes(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: RustleMemory,
    dst: Value,
    src: Value,
    bytes: Value,
) {
    use crate::inline_asm::{CInlineAsmOperand, codegen_inline_asm_inner};
    use rustc_ast::ast::{InlineAsmOptions, InlineAsmTemplatePiece};
    use rustc_target::asm::{InlineAsmReg, InlineAsmRegOrRegClass, X86InlineAsmReg as Reg};

    let input = |r, value| CInlineAsmOperand::In {
        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)),
        value,
    };
    let (source, asm) = match op {
        RustleMemory::Fill => (Reg::ax, "rep stosb"),
        RustleMemory::Copy => (Reg::si, "rep movsb"),
        // Copy backwards when dst is above src without changing DF.
        RustleMemory::Move => (
            Reg::si,
            "test rcx, rcx\njz 4f\ncmp rdi, rsi\njbe 3f\n\
             2:\nmov al, [rsi+rcx-1]\nmov [rdi+rcx-1], al\ndec rcx\njnz 2b\njmp 4f\n\
             3:\nrep movsb\n4:",
        ),
    };
    codegen_inline_asm_inner(
        fx,
        &[InlineAsmTemplatePiece::String(asm.to_owned().into())],
        &[input(Reg::cx, bytes), input(Reg::di, dst), input(source, src)],
        InlineAsmOptions::NOSTACK,
    );
}

fn rustle_direct_memory<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    intrinsic: &str,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
    span: Span,
) {
    let tcx = fx.tcx;
    let invalid = || -> ! {
        tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"))
    };
    let [dst, src, len, flag] = args else { invalid() };
    let (name, suffix) = intrinsic.rsplit_once('.').unwrap();
    let op = match name {
        "llvm.memset.p0" | "llvm.memset.inline.p0" => RustleMemory::Fill,
        "llvm.memcpy.p0.p0" | "llvm.memcpy.inline.p0.p0" => RustleMemory::Copy,
        "llvm.memmove.p0.p0" => RustleMemory::Move,
        _ => invalid(),
    };
    let dst_ty = fx.monomorphize(dst.node.ty(fx.mir, tcx));
    let src_ty = fx.monomorphize(src.node.ty(fx.mir, tcx));
    let len_ty = fx.monomorphize(len.node.ty(fx.mir, tcx));
    let thin_ptr = |ty: Ty<'tcx>| ty.is_raw_ptr() && fx.layout_of(ty).size.bytes() == 8;
    let valid_src = match op {
        RustleMemory::Fill => src_ty.is_integral() && fx.layout_of(src_ty).size.bytes() == 1,
        _ => thin_ptr(src_ty),
    };
    let bits = if suffix == "i32" { 32 } else { 64 };
    if !ret.layout().ty.is_unit()
        || !thin_ptr(dst_ty)
        || !valid_src
        || !len_ty.is_integral()
        || fx.layout_of(len_ty).size.bits() != bits
        || !flag.node.ty(fx.mir, tcx).is_bool()
        || flag.node.constant().is_none()
    {
        invalid();
    }
    if name.contains(".inline.") {
        // These declarations prohibit calls, including the assembler
        // wrappers used below. Only lower constants with a bounded expansion.
        let Some(count) = len.node.constant()
            .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
        else {
            tcx.dcx().span_fatal(span, format!("{intrinsic} requires a constant length"));
        };
        let bytes = if bits == 32 { u64::from(count.to_u32()) } else { count.to_u64() };
        if bytes == 0 {
            return;
        }
        let Some(flag) = crate::constant::mir_operand_get_const_val(fx, &flag.node) else {
            invalid();
        };
        let dst = codegen_operand(fx, &dst.node).load_scalar(fx);
        let src = codegen_operand(fx, &src.node).load_scalar(fx);
        rustle_inline_memory(fx, op, dst, src, bytes, flag.to_u8() != 0);
        return;
    }
    let dst = codegen_operand(fx, &dst.node).load_scalar(fx);
    let src = codegen_operand(fx, &src.node).load_scalar(fx);
    let len = codegen_operand(fx, &len.node).load_scalar(fx);
    let bytes = clif_intcast(fx, len, types::I64, false);
    // Both values of the volatile immediate use the same side-effecting
    // assembly. No optimization can remove or merge volatile transfers.
    rustle_memory_bytes(fx, op, dst, src, bytes);
}

fn rustle_inline_memory(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: RustleMemory,
    mut dst: Value,
    mut src: Value,
    mut bytes: u64,
    volatile: bool,
) {
    let fill = match op {
        RustleMemory::Fill => true,
        RustleMemory::Copy => false,
        RustleMemory::Move => unreachable!(),
    };
    // Bound code size regardless of the length immediate. Count bytes
    // modulo the pointer width and stop at equality, even for a high-bit
    // length. The caller already removed zero-length operations.
    if volatile || bytes > 64 {
        let stride = if volatile { 1 } else { 16 };
        let end = bytes - bytes % stride;
        let limit = fx.bcx.ins().iconst(types::I64, end as i64);
        let zero = fx.bcx.ins().iconst(types::I64, 0);
        let pattern = if fill && !volatile {
            fx.bcx.ins().splat(types::I8X16, src)
        } else {
            src
        };
        let body = fx.bcx.create_block();
        let done = fx.bcx.create_block();
        let offset = fx.bcx.append_block_param(body, types::I64);
        fx.bcx.ins().jump(body, &[zero.into()]);
        fx.bcx.switch_to_block(body);
        let to = fx.bcx.ins().iadd(dst, offset);
        // CLIF has no volatile flag. On the pinned x64 backend these
        // side-effecting i8 atomics lower to a byte load and a byte store
        // followed by mfence. This orders accesses more strongly without
        // widening, eliding or introducing a read of the destination.
        let value = if fill {
            pattern
        } else {
            let from = fx.bcx.ins().iadd(src, offset);
            if volatile {
                fx.bcx.ins().atomic_load(types::I8, MemFlagsData::new(), from)
            } else {
                fx.bcx.ins().load(types::I8X16, MemFlagsData::new(), from, 0)
            }
        };
        if volatile {
            fx.bcx.ins().atomic_store(MemFlagsData::new(), value, to);
        } else {
            fx.bcx.ins().store(MemFlagsData::new(), value, to, 0);
        }
        let next = fx.bcx.ins().iadd_imm_u(offset, stride as i64);
        let finished = fx.bcx.ins().icmp(IntCC::Equal, next, limit);
        fx.bcx.ins().brif(finished, done, &[], body, &[next.into()]);
        fx.bcx.seal_block(body);
        fx.bcx.seal_block(done);
        fx.bcx.switch_to_block(done);
        bytes -= end;
        if bytes == 0 {
            return;
        }
        dst = fx.bcx.ins().iadd(dst, limit);
        if !fill {
            src = fx.bcx.ins().iadd(src, limit);
        }
    }
    if fill {
        crate::base::rustle_inline_fill(fx, dst, src, bytes);
    } else {
        // Unaligned, nonoverlapping regions with an exact-width tail.
        let mut offset = 0i32;
        for ty in [types::I8X16, types::I64, types::I32, types::I16, types::I8] {
            let width = ty.bytes() as i32;
            while offset + width <= bytes as i32 {
                let value = fx.bcx.ins().load(ty, MemFlagsData::new(), src, offset);
                fx.bcx.ins().store(MemFlagsData::new(), value, dst, offset);
                offset += width;
            }
        }
    }
}
