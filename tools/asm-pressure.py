"""Preserve scarce x86 registers when asm mixes constraints."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/inline_asm.rs"
text = source.read_text()


def replace(old, new, count=1):
    global text
    if text.count(old) != count:
        raise SystemExit(f"Unexpected Cranelift register allocation near {old[:64]!r}")
    text = text.replace(old, new)


replace("let map = allocatable_registers(", "let mut map = allocatable_registers(")
anchor = "        // Add explicit registers to the allocated set."
replace(anchor, '''        // The allocator places early outputs before inputs and late outputs.
        // Reordering operands alone cannot keep an early generic register from
        // blocking a later, narrower constraint. Prefer candidates that have no
        // alias in the narrower class, preserving the usual order within ties.
        if self.arch == InlineAsmArch::X86_64 {
            use X86InlineAsmRegClass as Class;
            let need_abcd = self.operands.iter().any(|operand| {
                let reg = match *operand {
                    CInlineAsmOperand::In { reg, .. }
                    | CInlineAsmOperand::Out { reg, .. }
                    | CInlineAsmOperand::InOut { reg, .. } => reg,
                    _ => return false,
                };
                reg == InlineAsmRegOrRegClass::RegClass(InlineAsmRegClass::X86(Class::reg_abcd))
            });
            // AH/BH/CH/DH are not encodable with a REX prefix. Prefer
            // the original low registers for the other operands, including
            // reg_byte and the :l modifier of a full register.
            let high_byte = self.template.iter().any(|piece| {
                matches!(piece, InlineAsmTemplatePiece::Placeholder { modifier: Some('h'), .. })
            });
            if need_abcd && !high_byte {
                for class in [Class::reg, Class::reg_byte] {
                    if let Some(candidates) = map.get_mut(&InlineAsmRegClass::X86(class)) {
                        candidates.sort_by_key(|reg| {
                            let mut scarce = false;
                            reg.overlapping_regs(|alias| {
                                use X86InlineAsmReg::{ax, bx, cx, dx};
                                scarce |= matches!(alias, InlineAsmReg::X86(ax | bx | cx | dx));
                            });
                            scarce
                        });
                    }
                }
            }
        }

''' + anchor)
replace('let reg = alloc_reg.expect("cannot allocate registers");', '''let reg = alloc_reg.unwrap_or_else(|| {
                        self.tcx.dcx().fatal(format!(
                            "not enough registers for inline assembly constraint {class:?}"
                        ))
                    });''', 3)
source.write_text(text)
