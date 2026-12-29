"""Route compiler-generated x86-64 returns through __x86_return_thunk."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected {file} anchor {anchor!r}")
    path.write_text(text.replace(anchor, new))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-return-thunk-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if rustle_thunk(sess) && (jit || !crate::rustle_can_pad(sess)
            || sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu")
    {
        sess.dcx().fatal("external return thunks require x86-64 GNU/Linux AOT code generation");
    }
""")
with (src / "lib.rs").open("a") as out:
    out.write("""
fn rustle_thunk(sess: &rustc_session::Session) -> bool {
    sess.opts.unstable_opts.function_return == rustc_session::config::FunctionReturn::ThunkExtern
}

fn rustle_return(sess: &rustc_session::Session) -> &'static str {
    if rustle_thunk(sess) { "jmp __x86_return_thunk" } else { "ret" }
}
""")
module = "unwind_module.rs"
replace(module, "    gnu_retain: bool,", "    gnu_retain: bool,\n    pub(crate) return_thunk: bool,")
replace(module, "gnu_retain: false,", "gnu_retain: false, return_thunk: false,")
anchor = "    if tcx.sess.opts.unstable_opts.emit_stack_sizes {"
replace("driver/aot.rs", anchor, "    module.return_thunk = crate::rustle_thunk(tcx.sess);\n" + anchor)
anchor = "        if let Some(pad) = self.entry_pads.get_mut(&func) {"
replace(module, anchor, """        if self.return_thunk {
            let sig = self.module.make_signature();
            let thunk = self.module.declare_function("__x86_return_thunk", Linkage::Import, &sig)?;
            let name = ctx.func.declare_imported_user_function(cranelift_codegen::ir::UserExternalName {
                namespace: 0, index: thunk.as_u32(),
            });
            ctx.func.rustle_return = Some(name);
        }
""" + anchor)

# Generated helper epilogues must obey the same policy. Do not rewrite any
# instructions supplied by the user, including naked_asm! and global_asm!.
asm = "inline_asm.rs"
replace(asm, "Self::epilogue(&mut generated_asm, self.arch, may_unwind, rsp_cfi);",
        "Self::epilogue(&mut generated_asm, self.arch, may_unwind, rsp_cfi, crate::rustle_return(self.tcx.sess));")
replace(asm, "fn epilogue(generated_asm: &mut String, arch: InlineAsmArch, may_unwind: bool, rsp_cfi: bool)",
        "fn epilogue(generated_asm: &mut String, arch: InlineAsmArch, may_unwind: bool, rsp_cfi: bool, ret: &str)")
anchor = r'''                generated_asm.push_str("    ret\n");
            }
            InlineAsmArch::AArch64'''
replace(asm, anchor, anchor.replace(r'generated_asm.push_str("    ret\n");',
                                    r'generated_asm.push_str(&format!("    {ret}\n"));'))
abi = "abi/mod.rs"
anchor = "    let name = format!(\"__rustle_tail_exit_{:016x}\", hash.finish());"
replace(abi, anchor, "    let ret = crate::rustle_return(fx.tcx.sess);\n" + anchor)
replace(abi, r"movq %rsi, %rdx\nret\n", r"movq %rsi, %rdx\n{ret}\n")
replace(abi, "rustle_stack_transfer(&name,", "rustle_stack_transfer(crate::rustle_return(fx.tcx.sess), &name,")
replace(abi, "fn rustle_stack_transfer(\n", "fn rustle_stack_transfer(\n    ret: &str,\n")
replace(abi, "         ret\"", "         {ret}\"")
anchor = "    let frame = rustle_frame(body, plan.stack, align.max(64), offset, cfi);"
replace(abi, anchor, r'''    let ret = if entry_pad.as_ref().is_some_and(|pad| pad.xray_exit) {
        let sled = if crate::rustle_thunk(tcx.sess) {
            ".byte 0xeb,9\n.fill 9,1,0x90\njmp __x86_return_thunk"
        } else {
            "ret\n.fill 10,1,0x90"
        };
        format!(".balign 2,0x90\n.L{body}_xray_exit:\n{sled}")
    } else {
        crate::rustle_return(tcx.sess).to_owned()
    };
''' + anchor)
replace(abi, r"{restore}\nret\n", r"{restore}\n{ret}\n")
anchor = r'    let save = helper("save", "movq %rax, (%rdi)\nret");'
replace(abi, anchor, r'''    let ret = crate::rustle_return(fx.tcx.sess);
    let save = helper("save", &format!("movq %rax, (%rdi)\n{ret}"));''')
anchor = r'"cmpq (%rdi), %rax\njne 1f\nret\n1: jmp __stack_chk_fail@PLT"'
replace(abi, anchor, '&format!(' + anchor.replace('ret', '{ret}') + ')')
anchor = '    let name = format!("__rustle_cx16_{:016x}", hash.finish());'
replace("intrinsics/mod.rs", anchor, "    let ret = crate::rustle_return(fx.tcx.sess);\n" + anchor)
replace("intrinsics/mod.rs", "\nret\n{end}", "\n{ret}\n{end}")
