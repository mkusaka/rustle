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
        if bytes > 64 {
            tcx.dcx().span_fatal(span, format!("{intrinsic} supports at most 64 bytes"));
        }
        let Some(flag) = crate::constant::mir_operand_get_const_val(fx, &flag.node) else {
            invalid();
        };
        // CLIF loads and stores have no volatile flag. Reject a request
        // that could lose observable accesses during optimization.
        if flag.to_u8() != 0 {
            tcx.dcx().span_fatal(span, format!("unsupported volatile {intrinsic}"));
        }
        let dst = codegen_operand(fx, &dst.node).load_scalar(fx);
        let src = codegen_operand(fx, &src.node).load_scalar(fx);
        match op {
            RustleMemory::Fill => crate::base::rustle_inline_fill(fx, dst, src, bytes),
            RustleMemory::Copy => {
                // Unaligned, nonoverlapping regions. Exact-width tail to
                // avoid reading or writing past the specified byte count.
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
            RustleMemory::Move => unreachable!(),
        }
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
