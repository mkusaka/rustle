"""Preserve SysV stack alignment and quoted data in x86-64 GNU assembly."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
inline = src / "inline_asm.rs"
assembly = src / "global_asm.rs"


def replace(text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift assembly source near {old[:64]!r}")
    return text.replace(old, new)


prologue = "        Self::prologue(&mut generated_asm, self.arch);"
epilogue = "            Self::epilogue(&mut generated_asm, self.arch);"
text = replace(
    inline.read_text(),
    prologue,
    prologue + r'''
        // Entry has rsp % 16 == 8. Saving rbp and rbx leaves that
        // unchanged, so reserve another word before any nested calls.
        // LEA leaves flags intact for options(preserves_flags).
        let align_sysv = self.arch == InlineAsmArch::X86_64
            && self.tcx.sess.target.os == rustc_target::spec::Os::Linux;
        if align_sysv {
            generated_asm.push_str("    lea rsp, [rsp-8]\n");
        }''',
)
text = replace(
    text,
    epilogue,
    r'''            if align_sysv {
                generated_asm.push_str("    lea rsp, [rsp+8]\n");
            }
''' + epilogue,
)
global_text = replace(
    assembly.read_text(),
    '''        .map(|line| if let Some(index) = line.find("//") { &line[0..index] } else { line })''',
    '''        .map(strip_asm_comment)''',
)
global_text += r'''
// LLVM-style line comments are not recognized by GNU as on x86. Do not
// truncate a string directive, including strings containing escaped quotes.
fn strip_asm_comment(line: &str) -> &str {
    let mut quoted = false;
    let mut bytes = line.bytes().enumerate().peekable();
    while let Some((i, byte)) = bytes.next() {
        match byte {
            b'\\' if quoted => { bytes.next(); }
            b'"' => quoted = !quoted,
            b'/' if !quoted && matches!(bytes.peek(), Some((_, b'/'))) => return &line[..i],
            _ => {}
        }
    }
    line
}
'''
inline.write_text(text)
assembly.write_text(global_text)
