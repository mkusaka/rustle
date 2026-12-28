"""Route Linux x86-64 asm unwind edges through Cranelift's normal landing pads."""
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
                    && (fx.tcx.sess.target.arch != rustc_target::spec::Arch::X86_64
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
        if may_unwind {
            generated_asm.push_str("    .cfi_startproc\n");
        }
''' + anchor + r'''
        if may_unwind {
            // RBP names the caller's saved frame pointer, regardless of
            // pushes made by the user template. An unwind bypasses our
            // regular restores, so RBX and R12..R15 need CFA-relative copies.
            for r in 12..=15 {
                writeln!(generated_asm, "    push r{r}").unwrap();
                writeln!(generated_asm, "    .cfi_offset r{r}, -{}", 32 + (r - 12) * 8).unwrap();
            }
        }''')
anchor = "            Self::epilogue(&mut generated_asm, self.arch);"
text = replace(text, anchor, r'''            if may_unwind {
                for r in (12..=15).rev() {
                    writeln!(generated_asm, "    pop r{r}").unwrap();
                    writeln!(generated_asm, "    .cfi_restore r{r}").unwrap();
                }
            }
''' + anchor)
anchor = "            Self::epilogue_noreturn(&mut generated_asm, self.arch);\n        }"
text = replace(text, anchor, anchor + r'''
        if may_unwind {
            generated_asm.push_str("    .cfi_endproc\n");
        }''')
# Keep unwind state valid at instruction boundaries inside the prologue
# and epilogue, including the RET after RBP has already been restored.
for method in ("prologue", "epilogue"):
    text = replace(text, f"Self::{method}(&mut generated_asm, self.arch);",
                   f"Self::{method}(&mut generated_asm, self.arch, may_unwind);")
    text = replace(text, f"fn {method}(generated_asm: &mut String, arch: InlineAsmArch)",
                   f"fn {method}(generated_asm: &mut String, arch: InlineAsmArch, may_unwind: bool)")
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
base.write_text(driver)
inline.write_text(text)
