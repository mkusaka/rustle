"""Use the fourth implicit reg_abcd register in the x86-64 SysV wrapper."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/inline_asm.rs"
text = source.read_text()


def replace(old, new, count=1):
    global text
    if text.count(old) != count:
        raise SystemExit(f"Unexpected Cranelift RBX transfer near {old[:64]!r}")
    text = text.replace(old, new)


anchor = "        // Add explicit registers to the allocated set."
replace(anchor, '''        // Keep rustc's explicit RBX restriction. The indirect reg_abcd
        // constraint, however, may need all four registers. Try BX last.
        if self.arch == InlineAsmArch::X86_64
            && self.tcx.sess.target.os == rustc_target::spec::Os::Linux
        {
            map.entry(InlineAsmRegClass::X86(X86InlineAsmRegClass::reg_abcd))
                .or_default().insert(InlineAsmReg::X86(X86InlineAsmReg::bx));
        }

''' + anchor)
replace("            if need_save {", """            // The wrapper already saves the original RBX in its prologue.
            if need_save && reg != InlineAsmReg::X86(X86InlineAsmReg::bx) {""")
replace(r'''        if align_sysv {
            generated_asm.push_str("    lea rsp, [rsp-8]\n");
        }''', r'''        let bx = InlineAsmReg::X86(X86InlineAsmReg::bx);
        let uses_bx = align_sysv && self.registers.contains(&Some(bx));
        let mut restore_base = String::new();
        if uses_bx {
            // The caller's RBX is already saved. Keep the I/O block address
            // in the alignment word above RSP, outside the user's red zone.
            generated_asm.push_str("    push rbx\n");
            if let Some(offset) = self.registers.iter().zip(&self.stack_slots_output)
                .find_map(|(reg, slot)| if *reg == Some(bx) { *slot } else { None })
            {
                // Capture the output before restoring the base on each exit.
                // No live scratch register, flags or frame pointer are touched.
                restore_base.push_str("    push rbx\n    mov rbx, [rsp+8]\n");
                writeln!(restore_base, "    pop qword ptr [rbx+0x{:x}]", offset.bytes()).unwrap();
            } else {
                restore_base.push_str("    mov rbx, [rsp]\n");
            }
        } else if align_sysv {
            generated_asm.push_str("    lea rsp, [rsp-8]\n");
        }''')
replace('''            self.restore_register(&mut generated_asm, self.arch, reg, slot);
        }

        if is_x86''', '''            if !uses_bx || reg != bx {
                self.restore_register(&mut generated_asm, self.arch, reg, slot);
            }
        }
        // Load RBX last, after all other inputs have used it as the base.
        if uses_bx && let Some(slot) = self.registers.iter().zip(&self.stack_slots_input)
            .find_map(|(reg, slot)| if *reg == Some(bx) { *slot } else { None })
        {
            self.restore_register(&mut generated_asm, self.arch, bx, slot);
        }

        if is_x86''')
for value, indent in (("0", 20), ("{target}", 24)):
    line = " " * indent + 'writeln!(generated_asm, "    mov dword ptr [rbx], ' + value + '").unwrap();'
    replace(line, " " * indent + "generated_asm.push_str(&restore_base);\n" + line)
replace('''                writeln!(generated_asm, ".L{asm_name}_done:").unwrap();
            }''', '''                writeln!(generated_asm, ".L{asm_name}_done:").unwrap();
            } else {
                generated_asm.push_str(&restore_base);
            }''')
replace('''                self.save_register(&mut generated_asm, self.arch, reg, slot);
            }

            // Restore clobbered registers''', '''                if !uses_bx || reg != bx {
                    self.save_register(&mut generated_asm, self.arch, reg, slot);
                }
            }

            // Restore clobbered registers''')
source.write_text(text)
