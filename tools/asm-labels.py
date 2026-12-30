"""Lower Linux x86-64, AArch64 and RV64 asm label branches into MIR successor dispatch."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
base = src / "base.rs"
inline = src / "inline_asm.rs"


def replace(text, old, new, count=1):
    if text.count(old) != count:
        raise SystemExit(f"Unexpected Cranelift label lowering near {old[:64]!r}")
    return text.replace(old, new)


driver = replace(
    base.read_text(),
    """                if have_labels {""",
    """                if have_labels && (!matches!(fx.tcx.sess.target.arch,
                        rustc_target::spec::Arch::X86_64 | rustc_target::spec::Arch::AArch64
                        | rustc_target::spec::Arch::RiscV64)
                    || fx.tcx.sess.target.os != rustc_target::spec::Os::Linux
                    || fx.cgu_name == rustc_span::sym::dummy_cgu_name)
                {""",
)
driver = replace(driver, "                    targets.first().copied(),",
                 "                    targets,")
text = replace(inline.read_text(), "    Symbol {\n        symbol: String,",
               "    Label { target: usize },\n    Symbol {\n        symbol: String,")
text = replace(
    text,
    """    destination: Option<mir::BasicBlock>,
) {""",
    """    targets: &[mir::BasicBlock],
) {
    let destination = targets.first().copied();""",
)
text = replace(
    text,
    '''            InlineAsmOperand::Label { .. } => {
                span_bug!(span, "asm! label operands are not yet supported");
            }''',
    '''            InlineAsmOperand::Label { target_index } => {
                CInlineAsmOperand::Label { target: target_index }
            }''',
)
text = replace(
    text,
    """    codegen_inline_asm_inner(fx, template, &operands, options);""",
    """    let slot = emit_inline_asm(fx, template, &operands, options);
    if operands.iter().any(|op| matches!(op, CInlineAsmOperand::Label { .. })) {
        // MIR target 0 is the fallthrough, or the first label for noreturn.
        // All exits from the wrapper share the usual register restoration.
        let index = slot.load(fx, types::I32, MemFlagsData::trusted());
        let mut switch = cranelift_frontend::Switch::new();
        for (i, &dest) in targets.iter().enumerate().skip(1) {
            switch.set_entry(i as u128, fx.get_block(dest));
        }
        let first = fx.get_block(targets[0]);
        switch.emit(&mut fx.bcx, index, first);
        return;
    }""",
)
text = replace(
    text,
    """    // FIXME add .eh_frame unwind info directives""",
    """    emit_inline_asm(fx, template, operands, options);
}

fn emit_inline_asm<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    template: &[InlineAsmTemplatePiece],
    operands: &[CInlineAsmOperand<'tcx>],
    options: InlineAsmOptions,
) -> Pointer {
    // FIXME add .eh_frame unwind info directives""",
)
text = replace(text, "            CInlineAsmOperand::Const { value: _ } |",
               "            CInlineAsmOperand::Label { .. } | CInlineAsmOperand::Const { value: _ } |")
text = replace(text, "asm_gen.stack_slot_size, inputs, outputs);",
               "asm_gen.stack_slot_size, inputs, outputs)")
text = replace(
    text,
    "        let mut slot_size = Size::from_bytes(0);",
    """        // Reserve one private u32 before all register save and I/O slots.
        // AArch64 and RV64 also need eight bytes to preserve a scratch
        // register until all asm outputs have been captured.
        let mut slot_size = if !self.has_labels() {
            Size::ZERO
        } else if matches!(self.arch, InlineAsmArch::AArch64 | InlineAsmArch::RiscV64) {
            Size::from_bytes(16)
        } else {
            Size::from_bytes(4)
        };""",
)
text = replace(
    text,
    "    fn generate_asm_wrapper(&self, asm_name: &str) -> String {",
    """    fn has_labels(&self) -> bool {
        self.operands.iter().any(|op| matches!(op, CInlineAsmOperand::Label { .. }))
    }

    fn generate_asm_wrapper(&self, asm_name: &str) -> String {""",
)
text = replace(
    text,
    "        if !self.options.contains(InlineAsmOptions::NORETURN) {",
    "        if self.has_labels() || !self.options.contains(InlineAsmOptions::NORETURN) {",
    count=2,
)
text = replace(
    text,
    "                        CInlineAsmOperand::Symbol { ref symbol } => {",
    """                        CInlineAsmOperand::Label { .. } => {
                            write!(generated_asm, ".L{asm_name}_exit_{operand_idx}").unwrap();
                        }
                        CInlineAsmOperand::Symbol { ref symbol } => {""",
)
text = replace(
    text,
    "            // Read output registers",
    r'''            if self.has_labels() && matches!(self.arch, InlineAsmArch::AArch64 | InlineAsmArch::RiscV64) {
                // x19 and s1 hold the wrapper's private slot throughout
                // the template. Preserve x16/t0 even for explicit outputs.
                let arm = self.arch == InlineAsmArch::AArch64;
                let exit = |asm: &mut String, target: usize| {
                    if arm {
                        asm.push_str("    str x16, [x19, #8]\n");
                        writeln!(asm, "    movz w16, #{}", target & 0xffff).unwrap();
                        if target > 0xffff {
                            writeln!(asm, "    movk w16, #{}, lsl #16", target >> 16).unwrap();
                        }
                        asm.push_str("    str w16, [x19]\n    ldr x16, [x19, #8]\n");
                        writeln!(asm, "    b .L{asm_name}_resume").unwrap();
                    } else {
                        asm.push_str("    sd t0, 8(s1)\n");
                        writeln!(asm, "    li t0, {target}").unwrap();
                        asm.push_str("    sw t0, 0(s1)\n    ld t0, 8(s1)\n");
                        writeln!(asm, "    j .L{asm_name}_resume").unwrap();
                    }
                };
                if self.options.contains(InlineAsmOptions::NORETURN) {
                    generated_asm.push_str(if arm { "    brk #0\n" } else { "    ebreak\n" });
                } else {
                    exit(&mut generated_asm, 0);
                }
                for (index, op) in self.operands.iter().enumerate() {
                    if let CInlineAsmOperand::Label { target } = op {
                        writeln!(generated_asm, ".L{asm_name}_exit_{index}:").unwrap();
                        exit(&mut generated_asm, *target);
                    }
                }
                writeln!(generated_asm, ".L{asm_name}_resume:").unwrap();
            } else if self.has_labels() {
                // The template has switched back from AT&T syntax at this
                // point. MOV and JMP preserve flags and all output registers.
                if self.options.contains(InlineAsmOptions::NORETURN) {
                    generated_asm.push_str("    ud2\n");
                } else {
                    writeln!(generated_asm, "    mov dword ptr [rbx], 0").unwrap();
                    writeln!(generated_asm, "    jmp .L{asm_name}_done").unwrap();
                }
                for (i, op) in self.operands.iter().enumerate() {
                    if let CInlineAsmOperand::Label { target } = op {
                        writeln!(generated_asm, ".L{asm_name}_exit_{i}:").unwrap();
                        writeln!(generated_asm, "    mov dword ptr [rbx], {target}").unwrap();
                        writeln!(generated_asm, "    jmp .L{asm_name}_done").unwrap();
                    }
                }
                writeln!(generated_asm, ".L{asm_name}_done:").unwrap();
            }

            // Read output registers''',
)
text = replace(text, "    outputs: Vec<(Size, CPlace<'tcx>)>,\n) {",
               "    outputs: Vec<(Size, CPlace<'tcx>)>,\n) -> Pointer {")
text = replace(text, "        place.write_cvalue(fx, CValue::by_val(value, place.layout()));\n    }\n}",
               "        place.write_cvalue(fx, CValue::by_val(value, place.layout()));\n    }\n    stack_slot\n}")
base.write_text(driver)
inline.write_text(text)
