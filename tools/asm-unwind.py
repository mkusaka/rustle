"""Route Linux x86-64, AArch64 and RV64 asm unwind edges through Cranelift's normal landing pads."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
base = src / "base.rs"
inline = src / "inline_asm.rs"


def replace(text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift asm unwind lowering near {old[:64]!r}")
    return text.replace(old, new)


driver = replace(base.read_text(), '''                unwind: _,
            } => {
                if options.contains(InlineAsmOptions::MAY_UNWIND) {''', '''                unwind,
            } => {
                if options.contains(InlineAsmOptions::MAY_UNWIND)
                    && (!(matches!(fx.tcx.sess.target.arch,
                        rustc_target::spec::Arch::X86_64 | rustc_target::spec::Arch::AArch64)
                        || (fx.tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64
                            && matches!(fx.tcx.sess.opts.target_triple.to_string().as_str(),
                                "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl")
                            && fx.tcx.asm_target_features(fx.instance.def_id())
                                .contains(&rustc_span::Symbol::intern("d"))))
                        || fx.tcx.sess.target.os != rustc_target::spec::Os::Linux
                        || fx.cgu_name == rustc_span::sym::dummy_cgu_name
                        || !cfg!(feature = "unwinding"))
                {''')
driver = replace(driver, '''                    *options,
                    targets,
''', '''                    *options,
                    targets,
                    *unwind,
''')
text = replace(inline.read_text(), '''    targets: &[mir::BasicBlock],
) {''', '''    targets: &[mir::BasicBlock],
    unwind: UnwindAction,
) {''')
text = replace(text, '''    let slot = emit_inline_asm(fx, template, &operands, options, &extra_words);''',
               '''    let edge = options.contains(InlineAsmOptions::MAY_UNWIND).then_some((span, unwind));
    let slot = emit_inline_asm(fx, template, &operands, options, &extra_words, edge);''')
text = replace(text, '''    emit_inline_asm(fx, template, operands, options, &[]);''',
               '''    emit_inline_asm(fx, template, operands, options, &[], None);''')
text = replace(text, '''    extra_words: &[(usize, Size, Value)],
) -> Pointer {
    // FIXME add .eh_frame unwind info directives''',
               '''    extra_words: &[(usize, Size, Value)],
    edge: Option<(Span, UnwindAction)>,
) -> Pointer {''')
text = replace(text, '''    call_inline_asm(fx, &asm_name, asm_gen.stack_slot_size, inputs, outputs)''',
               '''    call_inline_asm(fx, &asm_name, asm_gen.stack_slot_size, inputs, outputs, edge)''')
text = replace(text, '''    outputs: Vec<(Size, CPlace<'tcx>)>,
) -> Pointer {''', '''    outputs: Vec<(Size, CPlace<'tcx>)>,
    edge: Option<(Span, UnwindAction)>,
) -> Pointer {''')
text = replace(text, '''    // FIXME use try_call once unwinding inline assembly is supported
    fx.bcx.ins().call(inline_asm_func, &[stack_slot_addr]);''', '''    if let Some((span, unwind)) = edge {
        codegen_call_with_unwind_action(
            fx, span, CallTarget::Direct(inline_asm_func), unwind, &[stack_slot_addr], None,
        );
    } else {
        fx.bcx.ins().call(inline_asm_func, &[stack_slot_addr]);
    }''')
anchor = "        Self::prologue(&mut generated_asm, self.arch);"
text = replace(text, anchor, r'''        let may_unwind = self.options.contains(InlineAsmOptions::MAY_UNWIND);
        // NOSTACK alone does not rule out a temporary change of RSP.
        // Only describe a single known instruction with register operands.
        // No user control transfers, extra saves in the I/O block or transient
        // RBX pushes are permitted in this frame. The call stays nounwind.
        let rsp_cfi = !may_unwind
            && self.arch == InlineAsmArch::X86_64
            && self.tcx.sess.target.os == rustc_target::spec::Os::Linux
            && self.tcx.sess.must_emit_unwind_tables()
            && self.options.contains(InlineAsmOptions::NOSTACK)
            && !self.options.contains(InlineAsmOptions::NORETURN)
            && !self.registers.contains(&Some(InlineAsmReg::X86(X86InlineAsmReg::bx)))
            && self.stack_slots_clobber.iter().all(Option::is_none)
            && self.registers.iter().all(Option::is_some)
            && rustle_stack_neutral(self.template);
        if may_unwind || rsp_cfi {
            generated_asm.push_str("    .cfi_startproc\n");
        }
''' + anchor + r'''
        if may_unwind && is_x86 {
            // RBP names the caller's saved frame pointer, regardless of
            // pushes made by the user template. An unwind bypasses our
            // regular restores, so RBX and R12..R15 need CFA-relative copies.
            for r in 12..=15 {
                writeln!(generated_asm, "    push r{r}").unwrap();
                writeln!(generated_asm, "    .cfi_offset r{r}, -{}", 32 + (r - 12) * 8).unwrap();
            }
        }''')
anchor = "            Self::epilogue(&mut generated_asm, self.arch);"
text = replace(text, anchor, r'''            if may_unwind && is_x86 {
                for r in (12..=15).rev() {
                    writeln!(generated_asm, "    pop r{r}").unwrap();
                    writeln!(generated_asm, "    .cfi_restore r{r}").unwrap();
                }
            }
''' + anchor)
anchor = "            Self::epilogue_noreturn(&mut generated_asm, self.arch);\n        }"
text = replace(text, anchor, anchor + r'''
        if may_unwind || rsp_cfi {
            generated_asm.push_str("    .cfi_endproc\n");
        }''')
# Keep unwind state valid at instruction boundaries inside the prologue
# and epilogue, including the RET after RBP has already been restored.
for method in ("prologue", "epilogue"):
    text = replace(text, f"Self::{method}(&mut generated_asm, self.arch);",
                   f"Self::{method}(&mut generated_asm, self.arch, may_unwind, rsp_cfi);")
    text = replace(text, f"fn {method}(generated_asm: &mut String, arch: InlineAsmArch)",
                   f"fn {method}(generated_asm: &mut String, arch: InlineAsmArch, may_unwind: bool, rsp_cfi: bool)")
for instruction, cfi in (
    ("push rbp", r".cfi_def_cfa_offset 16\n    .cfi_offset rbp, -16"),
    ("mov rbp,rsp", ".cfi_def_cfa_register rbp"),
    ("push rbx", ".cfi_offset rbx, -24"),
    ("pop rbx", ".cfi_restore rbx"),
    ("pop rbp", r".cfi_def_cfa rsp, 8\n    .cfi_restore rbp"),
):
    anchor = f'                generated_asm.push_str("    {instruction}\\n");'
    if instruction == "push rbx":
        anchor += " // rbx is callee saved"
    text = replace(text, anchor, anchor +
                   f'\n                if may_unwind {{ generated_asm.push_str("    {cfi}\\n"); }}')
    if instruction != "mov rbp,rsp":
        row = {
            "push rbx": r".cfi_def_cfa_offset 24\n    .cfi_offset rbx, -24",
            "pop rbx": r".cfi_def_cfa_offset 16\n    .cfi_restore rbx",
        }.get(instruction, cfi)
        text = replace(text, anchor, anchor +
                       f'\n                if rsp_cfi {{ generated_asm.push_str("    {row}\\n"); }}')
for adjustment, offset, indent in (("-8", 32, 12), ("+8", 24, 16)):
    anchor = f'generated_asm.push_str("    lea rsp, [rsp{adjustment}]\\n");'
    text = replace(text, anchor, anchor + "\n" + " " * indent +
                   f'if rsp_cfi {{ generated_asm.push_str("    .cfi_def_cfa_offset {offset}\\n"); }}')
text += r'''
fn rustle_stack_neutral(template: &[InlineAsmTemplatePiece]) -> bool {
    use InlineAsmTemplatePiece::{Placeholder as Reg, String as Text};

    match template {
        [Text(op)] => matches!(op.trim_matches([' ', '\t']), "nop" | "pause" | "lfence" | "mfence" | "sfence"),
        [Text(op), Reg { .. }] if op.ends_with([' ', '\t']) => {
            matches!(op.trim_matches([' ', '\t']), "inc" | "dec" | "neg" | "not" | "bswap")
        }
        [Text(op), Reg { .. }, Text(comma), Reg { .. }]
            if op.ends_with([' ', '\t']) && comma.trim_matches([' ', '\t']) == "," =>
        {
            matches!(
                op.trim_matches([' ', '\t']),
                "mov" | "add" | "sub" | "or" | "xor" | "and" | "cmp" | "test" | "xchg"
            )
        }
        _ => false,
    }
}
'''
# AArch64 wrappers keep x29 fixed while the template runs. Place every
# AAPCS64 nonvolatile register in the frame, since the normal clobber
# restores from the I/O block are bypassed when the nested call unwinds.
anchor = r'                generated_asm.push_str("    stp fp, lr, [sp, #-32]!\n");'
text = replace(text, anchor, r'''                if may_unwind {
                    generated_asm.push_str(
                        "    stp fp, lr, [sp, #-160]!\n    .cfi_def_cfa_offset 160\n\
                         .cfi_offset 29, -160\n    .cfi_offset 30, -152\n\
                         mov fp, sp\n    .cfi_def_cfa_register 29\n",
                    );
                    for (prefix, first, end, base, dwarf) in [('x', 19, 29, 16, 0), ('d', 8, 16, 96, 64)] {
                        for r in (first..end).step_by(2) {
                            let slot = base + (r - first) * 8;
                            writeln!(generated_asm, "    stp {prefix}{r}, {prefix}{}, [sp, #{slot}]", r + 1).unwrap();
                            writeln!(generated_asm, "    .cfi_offset {}, -{}", dwarf + r, 160 - slot).unwrap();
                            writeln!(generated_asm, "    .cfi_offset {}, -{}", dwarf + r + 1, 152 - slot).unwrap();
                        }
                    }
                    generated_asm.push_str("    mov x19, x0\n");
                    return;
                }
''' + anchor)
anchor = r'                generated_asm.push_str("    ldr x19, [sp, #24]\n");'
text = replace(text, anchor, r'''                if may_unwind {
                    for (prefix, first, end, base, dwarf) in [('d', 8, 16, 96, 64), ('x', 19, 29, 16, 0)] {
                        for r in (first..end).step_by(2) {
                            let slot = base + (r - first) * 8;
                            writeln!(generated_asm, "    ldp {prefix}{r}, {prefix}{}, [sp, #{slot}]", r + 1).unwrap();
                            writeln!(generated_asm, "    .cfi_restore {}", dwarf + r).unwrap();
                            writeln!(generated_asm, "    .cfi_restore {}", dwarf + r + 1).unwrap();
                        }
                    }
                    generated_asm.push_str(
                        "    ldp fp, lr, [sp], #160\n    .cfi_def_cfa sp, 0\n\
                         .cfi_restore 29\n    .cfi_restore 30\n    ret\n",
                    );
                    return;
                }
''' + anchor)

# The lp64d ABI preserves s0..s11 and fs0..fs11. Anchor the CFA to s0
# because templates may change sp before calling into Rust. The wrapper
# reserves s1 for its I/O block. Both are unavailable as asm operands.
anchor = r'                generated_asm.push_str("    addi sp, sp, -16\n");'
text = replace(text, anchor, r'''                if may_unwind {
                    generated_asm.push_str(
                        "    addi sp, sp, -208\n    .cfi_def_cfa_offset 208\n\
                         sd ra, 200(sp)\n    .cfi_offset 1, -8\n",
                    );
                    for (i, reg) in [8, 9, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27].into_iter().enumerate() {
                        let slot = 192 - i * 16;
                        writeln!(generated_asm, "    sd x{reg}, {slot}(sp)").unwrap();
                        writeln!(generated_asm, "    .cfi_offset {reg}, -{}", 208 - slot).unwrap();
                        writeln!(generated_asm, "    fsd f{reg}, {}(sp)", slot - 8).unwrap();
                        writeln!(generated_asm, "    .cfi_offset {}, -{}", reg + 32, 216 - slot).unwrap();
                    }
                    generated_asm.push_str("    addi s0, sp, 208\n    .cfi_def_cfa 8, 0\n    mv s1, a0\n");
                    return;
                }
''' + anchor)
anchor = r'                generated_asm.push_str("    ld s1, 0(sp)\n");'
text = replace(text, anchor, r'''                if may_unwind {
                    generated_asm.push_str("    .cfi_def_cfa 2, 208\n");
                    for (i, reg) in [8, 9, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27].into_iter().enumerate() {
                        let slot = 192 - i * 16;
                        writeln!(generated_asm, "    fld f{reg}, {}(sp)", slot - 8).unwrap();
                        writeln!(generated_asm, "    .cfi_restore {}", reg + 32).unwrap();
                        writeln!(generated_asm, "    ld x{reg}, {slot}(sp)").unwrap();
                        writeln!(generated_asm, "    .cfi_restore {reg}").unwrap();
                    }
                    generated_asm.push_str(
                        "    ld ra, 200(sp)\n    .cfi_restore 1\n\
                         addi sp, sp, 208\n    .cfi_def_cfa_offset 0\n    ret\n",
                    );
                    return;
                }
''' + anchor)
for op in ("sd", "ld"):
    anchor = f'                generated_asm.push_str("    {op} ");\n                reg.emit(generated_asm, InlineAsmArch::RiscV64, None).unwrap();'
    text = replace(text, anchor, '''                if reg.reg_class() == InlineAsmRegClass::RiscV(RiscVInlineAsmRegClass::freg) {
                    generated_asm.push_str("    f''' + op + ''' ");
                } else {
                    generated_asm.push_str("    ''' + op + ''' ");
                }
                reg.emit(generated_asm, InlineAsmArch::RiscV64, None).unwrap();''')

# RV64GC uses double-width slots even for narrow freg operands. The wrapper
# loads them with FLD, so fill the upper bits before crossing into assembly.
# F16 is allowed with F even without Zfh, where FLH would be unavailable.
anchor = "    let mut inputs = Vec::new();"
text = replace(text, anchor, """    let asm_input = |fx: &mut FunctionCx<'_, '_, 'tcx>, i: usize, value: Value| {
        if asm_gen.arch != InlineAsmArch::RiscV64
            || !asm_gen.registers[i].is_some_and(|r|
                r.reg_class() == InlineAsmRegClass::RiscV(RiscVInlineAsmRegClass::freg))
        {
            return value;
        }
        let ty = fx.bcx.func.dfg.value_type(value);
        if !matches!(ty, types::F16 | types::F32) {
            return value;
        }
        // NaN-box without converting the value or quieting signaling NaNs.
        let raw = fx.bcx.ins().bitcast(ty.as_int(), MemFlagsData::new(), value);
        let bits = fx.bcx.ins().uextend(types::I64, raw);
        let high = fx.bcx.ins().iconst(types::I64, -1_i64 << ty.bits());
        fx.bcx.ins().bor(bits, high)
    };
""" + anchor)
for value in ("value", "in_value"):
    anchor = f"inputs.push((asm_gen.stack_slots_input[i].unwrap(), *{value}));"
    text = replace(text, anchor, anchor.replace(f"*{value}", f"asm_input(fx, i, *{value})"))

base.write_text(driver)
inline.write_text(text)
