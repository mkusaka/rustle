"""Configure x86-64 indirect branch thunks for CLIF and assembly helpers."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected {file} anchor {anchor!r}")
    path.write_text(text.replace(anchor, new))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-retpoline-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if (rustle_indirect(sess).is_some() || sess.opts.unstable_opts.indirect_branch_cs_prefix)
        && (jit || !crate::rustle_can_pad(sess)
            || sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu")
    {
        sess.dcx().fatal("indirect branch thunks require x86-64 GNU/Linux AOT code generation");
    }
    if rustle_indirect(sess).is_some() && rustle_cet(sess) & 2 != 0 {
        sess.dcx().fatal("retpolines are incompatible with shadow stacks");
    }
""")
with (src / "lib.rs").open("a") as out:
    out.write(Path(__file__).with_suffix(".rs").read_text())

module = "unwind_module.rs"
replace(module, "    gnu_retain: bool,", """    gnu_retain: bool,
    pub(crate) indirect: Option<crate::IndirectThunk>,""")
replace(module, "gnu_retain: false,", "gnu_retain: false, indirect: None,")
anchor = "        if self.return_thunk {"
replace(module, anchor, """        if let Some(thunk) = self.indirect {
            let sig = self.module.make_signature();
            let id = self.module.declare_function(thunk.symbol, Linkage::Import, &sig)?;
            let name = ctx.func.declare_imported_user_function(cranelift_codegen::ir::UserExternalName {
                namespace: 0, index: id.as_u32(),
            });
            ctx.func.rustle_indirect = Some((name, thunk.prefix));
        }
""" + anchor)
replace("driver/aot.rs", "    let global_asm = String::new();", """    module.indirect = crate::rustle_indirect(tcx.sess);
    let global_asm = crate::rustle_retpoline_asm(module.indirect);""")
anchor = "        && !crate::rustle_ibt(fx.tcx.sess)"
replace("base.rs", anchor, anchor + "\n        && crate::rustle_indirect(fx.tcx.sess).is_none()")

# SysV helper code forms an indirect destination after assigning the
# argument registers. Route it through exactly the same R11 convention.
abi = "abi/mod.rs"
anchor = '    let name = format!("__rustle_wide_tail_{:016x}", hash.finish());'
replace(abi, anchor, anchor + """
    let jump = crate::rustle_branch(crate::rustle_indirect(fx.tcx.sess), "jmp", "%r11");""")
replace(abi, r"\njmp *%r11\n", r"\n{jump}\n")
replace(abi, "rustle_stack_transfer(crate::rustle_return(fx.tcx.sess),",
        "rustle_stack_transfer(crate::rustle_indirect(fx.tcx.sess), crate::rustle_return(fx.tcx.sess),")
replace(abi, "fn rustle_stack_transfer(\n", "fn rustle_stack_transfer(\n    thunk: Option<crate::IndirectThunk>,\n")
replace(abi, r'        return format!("{args}movl ${xmm}, %eax\njmp *{operand}");',
        r'''        let jump = crate::rustle_branch(thunk, "jmp", operand);
        return format!("{args}movl ${xmm}, %eax\n{jump}");''')
anchor = "    let frame = rustle_frame(name, outgoing, align, outgoing, cfi);"
replace(abi, anchor, anchor + """
    let call = crate::rustle_branch(thunk, "call", "%r11");""")
replace(abi, "         call *%r11\n", "         {call}\n")
