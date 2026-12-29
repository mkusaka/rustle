"""Keep ordinary x86-64 frame reads in the calling Rust function."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/inline_asm.rs"
text = path.read_text()


def replace(anchor, new):
    global text
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected asm frame anchor near {anchor!r}")
    text = text.replace(anchor, new)


# Keep the saved word for SysV alignment. Only an unwindable wrapper needs
# its own frame pointer to describe the CFA across pushes in the template.
anchor = r'                generated_asm.push_str("    mov rbp,rsp\n");'
replace(anchor, "                if may_unwind {\n    " + anchor + "\n                }")
anchor = "    let edge = options.contains(InlineAsmOptions::MAY_UNWIND).then_some((span, unwind));"
replace(anchor, """    if let Some(target) = destination
        && rustle_frame_read(fx, template, &operands, options)
    {
        let block = fx.get_block(target);
        fx.bcx.ins().jump(block, &[]);
        return;
    }

""" + anchor)
path.write_text(text + "\n" + Path(__file__).with_suffix(".rs").read_text())

# get_frame_pointer requires verification against the real ISA, including
# the preserve_frame_pointers setting. Default flags lose that information.
path = path.with_name("base.rs")
text = path.read_text()
replace("verify_func(tcx, &clif_comments, &func);", "verify_func(tcx, &clif_comments, &func, module.isa());")
anchor = "fn verify_func(tcx: TyCtxt<'_>, writer: &crate::pretty_clif::CommentWriter, func: &Function"
replace(anchor + ") {", anchor + ", isa: &dyn cranelift_codegen::isa::TargetIsa) {")
replace("""        let flags = cranelift_codegen::settings::Flags::new(cranelift_codegen::settings::builder());
        match cranelift_codegen::verify_function(func, &flags) {""",
        "        match cranelift_codegen::verify_function(func, isa) {")
path.write_text(text)
