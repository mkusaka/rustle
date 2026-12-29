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
        let mut legacy_regs = None;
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
            // AH/BH/CH/DH are not encodable with a REX prefix. Reserve
            // legacy registers for byte operands and potential MOVZX/MOVSX
            // destinations. Unmodified full-width scratch registers still
            // need to yield them when they occur before a byte operand.
            let high_byte = self.template.iter().any(|piece| {
                matches!(piece, InlineAsmTemplatePiece::Placeholder { modifier: Some('h'), .. })
            });
            if need_abcd {
                for class in [Class::reg, Class::reg_byte] {
                    if high_byte && class == Class::reg_byte {
                        continue;
                    }
                    if let Some(candidates) = map.get_mut(&InlineAsmRegClass::X86(class)) {
                        if high_byte {
                            legacy_regs = Some(candidates.clone());
                        }
                        candidates.sort_by_key(|reg| {
                            // RSI and RDI need no REX in address operands.
                            // Avoid moving R8..R15 ahead of legacy registers.
                            if high_byte {
                                use X86InlineAsmReg::{si, di};
                                return !matches!(*reg, InlineAsmReg::X86(si | di));
                            }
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
anchor = "        // Allocate out/inout/inlateout registers first because they are more constrained."
replace(anchor, '''        // Only the operand printed with a subregister modifier needs its
        // original preference. Unrelated early scratch operands can take
        // SI and DI, leaving AL/CL/DL available to pair with a high byte.
        let candidates_for = |index: usize, class: InlineAsmRegClass| {
            if let Some(legacy) = &legacy_regs
                && class == InlineAsmRegClass::X86(X86InlineAsmRegClass::reg)
                && self.template.iter().any(|piece| {
                    matches!(piece, InlineAsmTemplatePiece::Placeholder {
                        operand_idx, modifier: Some('l' | 'x' | 'e'), ..
                    } if *operand_idx == index)
                })
            {
                legacy
            } else {
                &map[&class]
            }
        };

''' + anchor)
replace("for &reg in &map[&class] {", "for &reg in candidates_for(i, class) {", 3)
replace('let reg = alloc_reg.expect("cannot allocate registers");', '''let reg = alloc_reg.unwrap_or_else(|| {
                        self.tcx.dcx().fatal(format!(
                            "not enough registers for inline assembly constraint {class:?}"
                        ))
                    });''', 3)
source.write_text(text)
