"""Lower s390x scalar asm operands, including stdarch facility discovery."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
path = src / "inline_asm.rs"
text = path.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected s390x asm lowering near {old[:50]!r}")
    text = text.replace(old, new)


# Upstream skips the instruction that fills stdarch's facility list.
start = text.index("    if fx.tcx.sess.target.arch == Arch::S390x\n")
stop = text.index("    // Evaluating an uninhabited input", start)
if "stfle" not in text[start:stop]:
    raise SystemExit("Unexpected s390x facility detection")
text = text[:start] + text[stop:]
replace("    asm_gen.allocate_stack_slots();", """
    if asm_gen.arch == InlineAsmArch::S390x {
        if fx.tcx.sess.opts.target_triple.to_string() != "s390x-unknown-linux-gnu"
            || options.contains(InlineAsmOptions::MAY_UNWIND)
        {
            fx.tcx.dcx().fatal("s390x assembly requires GNU Linux and a non-unwinding template");
        }
        for reg in asm_gen.registers.iter().flatten() {
            if !matches!(reg.reg_class(), InlineAsmRegClass::S390x(
                S390xInlineAsmRegClass::reg | S390xInlineAsmRegClass::reg_addr
                | S390xInlineAsmRegClass::freg))
            {
                fx.tcx.dcx().fatal("unsupported s390x assembly register class");
            }
        }
    }
    asm_gen.allocate_stack_slots();""")
# r11 is reserved by rustc. Keep the private slot pointer there while
# allowing the template to consume r2 and overwrite the return register.
for function, body in {
    "prologue": "stg %r11,88(%r15)\\nstg %r14,112(%r15)\\nlay %r15,-160(%r15)\\nlgr %r11,%r2",
    "epilogue": "lay %r15,160(%r15)\\nlg %r14,112(%r15)\\nlg %r11,88(%r15)\\nbr %r14",
    "epilogue_noreturn": ".short 0",
}.items():
    marker = f'            _ => unimplemented!("{function} for {{:?}}", arch),'
    replace(marker, f'            InlineAsmArch::S390x => generated_asm.push_str("{body}\\n"),\n' + marker)
for function, general, floating in (("save_register", "stg", "std"), ("restore_register", "lg", "ld")):
    marker = f'            _ => unimplemented!("{function} for {{:?}}", arch),'
    replace(marker, f'''            InlineAsmArch::S390x => {{
                let op = if reg.reg_class() == InlineAsmRegClass::S390x(S390xInlineAsmRegClass::freg) {{
                    "{floating}"
                }} else {{ "{general}" }};
                write!(generated_asm, "    {{op}} ").unwrap();
                reg.emit(generated_asm, arch, None).unwrap();
                writeln!(generated_asm, ", {{}}(%r11)", offset.bytes()).unwrap();
            }}
''' + marker)
# General registers use the least significant end of a big-endian slot.
# Floating scalars occupy the most significant end of the FPR.
for marker, ty in (("    for (offset, value) in inputs {", "fx.bcx.func.dfg.value_type(value)"),
                   ("        let value = stack_slot.offset(fx, i32::try_from(offset.bytes()).unwrap().into()).load(", "ty")):
    adjust = f"""
        let slot_ty = {ty};
        let offset = if fx.tcx.sess.target.arch == Arch::S390x && slot_ty.is_int() && slot_ty.bytes() < 8 {{
            offset + Size::from_bytes(8 - slot_ty.bytes())
        }} else {{ offset }};
"""
    replace(marker, marker + adjust if ty != "ty" else adjust + marker)
replace("        } else if matches!(self.arch, InlineAsmArch::AArch64 | InlineAsmArch::RiscV64) {",
        "        } else if matches!(self.arch, InlineAsmArch::AArch64 | InlineAsmArch::RiscV64 | InlineAsmArch::S390x) {")
marker = "            if self.has_labels() && matches!(self.arch, InlineAsmArch::AArch64 | InlineAsmArch::RiscV64) {"
replace(marker, r'''            if self.has_labels() && self.arch == InlineAsmArch::S390x {
                let exit = |asm: &mut String, target: usize| {
                    asm.push_str("stg %r0,8(%r11)\n");
                    writeln!(asm, "llilf %r0,{target}").unwrap();
                    asm.push_str("st %r0,0(%r11)\nlg %r0,8(%r11)\n");
                    writeln!(asm, "jg .L{asm_name}_resume").unwrap();
                };
                if self.options.contains(InlineAsmOptions::NORETURN) {
                    generated_asm.push_str(".short 0\n");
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
            } else ''' + marker.strip())
path.write_text(text)
path = src / "base.rs"
text = path.read_text()
replace("| rustc_target::spec::Arch::RiscV64)",
        "| rustc_target::spec::Arch::RiscV64 | rustc_target::spec::Arch::S390x)")
path.write_text(text)
