// PREFETCHW requires an additional CPU feature. Treat write intent as a
// temporal data hint on baseline x86-64, as for a read from the same line.
pub(super) fn prefetch_data(
    fx: &mut FunctionCx<'_, '_, '_>,
    ptr: Value,
    locality: u32,
) {
    let instruction = match locality {
        0 => "prefetchnta [rax]",
        1 => "prefetcht2 [rax]",
        2 => "prefetcht1 [rax]",
        3 => "prefetcht0 [rax]",
        _ => return,
    };
    codegen_inline_asm_inner(
        fx, &[InlineAsmTemplatePiece::String(instruction.into())],
        &[CInlineAsmOperand::In {
            reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)),
            value: ptr,
        }],
        InlineAsmOptions::NOSTACK,
    );
}
