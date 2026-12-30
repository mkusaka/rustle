"""Reject target requirements that Cranelift cannot honor in generated code."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def after(path, anchor, code):
    file = src / path
    text = file.read_text()
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected cross-target ABI staging anchor in " + path)
    file.write_text(text.replace(anchor, anchor + code))


after("lib.rs", "    fn target_config(&self, sess: &EarlySession) -> TargetConfig {", """
        if sess.target.env == Env::Sgx {
            sess.dcx().fatal("Rustle cannot provide the required SGX LVI hardening");
        }""")
after("lib.rs", "        let target_features = match sess.target.arch {", """
            Arch::X86_64 if rustle_softfloat(sess) => {
                vec![sym::fxsr, Symbol::intern("x87"), Symbol::intern("soft-float")]
            }
            Arch::S390x if rustle_softfloat(sess) => vec![Symbol::intern("soft-float")],
            Arch::AArch64 if rustle_softfloat(sess) => vec![],""")
after("lib.rs", "use rustc_target::spec::{Arch, CfgAbi, Env, Os};", """

fn rustle_softfloat(sess: &EarlySession) -> bool {
    if sess.target.arch == Arch::RiscV64 {
        return sess.target.llvm_abiname == rustc_target::spec::LlvmAbi::Lp64;
    }
    matches!(sess.target.arch, Arch::X86_64 | Arch::AArch64 | Arch::S390x)
        && sess.target.rustc_abi == Some(rustc_target::spec::RustcAbi::Softfloat)
}
""")

# Check Rust types before a soft-float ABI can erase their identity via
# integer casts. Check lowered aggregate signatures at both ends of calls.
after("abi/mod.rs", "    let call_conv = conv_to_call_conv(tcx.sess, fn_abi.conv, default_call_conv);", """
    if crate::rustle_softfloat(tcx.sess)
        && fn_abi.args.iter().chain(std::iter::once(&fn_abi.ret)).any(|arg| {
            let ty = arg.layout.ty;
            matches!(ty.kind(), ty::Float(_)) || ty.is_simd()
        })
    {
        tcx.dcx().fatal("Rustle cannot lower floating-point or SIMD soft-float signatures");
    }""")
after("abi/mod.rs", "    let returns = if adapted_register(&fn_abi.ret) { vec![] } else { returns };", """
    if crate::rustle_softfloat(tcx.sess)
        && params.iter().chain(&returns).any(|p| p.value_type.is_float() || p.value_type.is_vector())
    {
        tcx.dcx().fatal("Rustle cannot pass soft-float aggregates in floating-point or SIMD registers");
    }""")

# Integer signatures can still have floating-point intermediates.
after("base.rs", "    fx.bcx.seal_all_blocks();", """
    if crate::rustle_softfloat(tcx.sess) {
        let dfg = &fx.bcx.func.dfg;
        if dfg.values().any(|v| {
            let ty = dfg.value_type(v);
            ty.is_float() || ty.is_vector()
        }) {
            tcx.dcx().fatal("Rustle cannot emit floating-point or SIMD values on a soft-float target");
        }
    }""")

# On s390x a direct near call emits BRASL with a PLT relocation. A far
# call embeds the absolute address inline, which cannot be linked as PIC.
# Clone the reference so a separate func_addr keeps its original binding.
after("base.rs", "    fx.bcx.seal_all_blocks();", """
    if tcx.sess.target.arch == rustc_target::spec::Arch::S390x
        && tcx.sess.target.os == rustc_target::spec::Os::Linux
    {
        use cranelift_codegen::ir::InstructionData as Data;
        let f = &mut fx.bcx.func.stencil;
        for block in f.layout.blocks() {
            for inst in f.layout.block_insts(block) {
                let (Data::Call { func_ref, .. } | Data::TryCall { func_ref, .. })
                    = &mut f.dfg.insts[inst] else { continue };
                if !f.dfg.ext_funcs[*func_ref].colocated {
                    let mut direct = f.dfg.ext_funcs[*func_ref].clone();
                    direct.colocated = true;
                    *func_ref = f.dfg.ext_funcs.push(direct);
                }
            }
        }
    }""")

# The plugin is compiled for the host, while compiler-builtins uses the
# target's comparison result width. AArch64 returns a C int even on LP64.
quad = src / "codegen_f16_f128.rs"
text = quad.read_text()
anchor = "            let (name, int_cc) = match cc {"
if "use crate::compiler_builtins::CMP_RESULT_TY;" in text:
    if text.count(anchor) != 1 or text.count("CMP_RESULT_TY") != 3:
        raise SystemExit("Unexpected f128 comparison lowering")
    head, tail = text.split(anchor)
    quad.write_text(head + """            let cmp_result_ty = if fx.tcx.sess.target.arch == Arch::AArch64 {
                types::I32
            } else {
                CMP_RESULT_TY
            };
""" + anchor + tail.replace("CMP_RESULT_TY", "cmp_result_ty"))
