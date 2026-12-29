// PREFETCHW has no locality field. Without PRFCHW use the baseline
// locality hint for both reads and writes, including non-temporal data.
pub(super) fn prefetch_data(
    fx: &mut FunctionCx<'_, '_, '_>,
    ptr: Value,
    locality: u32,
    write: bool,
) {
    let write_hint = write
        && fx
            .tcx
            .asm_target_features(fx.instance.def_id())
            .contains(&Symbol::intern("prfchw"));
    let instruction = match locality {
        0..=3 if write_hint => "prefetchw [rax]",
        0 => "prefetchnta [rax]",
        1 => "prefetcht2 [rax]",
        2 => "prefetcht1 [rax]",
        3 => "prefetcht0 [rax]",
        _ => return,
    };
    codegen_inline_asm_inner(
        fx,
        &[InlineAsmTemplatePiece::String(instruction.into())],
        &[CInlineAsmOperand::In {
            reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)),
            value: ptr,
        }],
        InlineAsmOptions::NOSTACK,
    );
}
