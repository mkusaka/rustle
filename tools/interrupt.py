"""Allow symbol-only x86-interrupt declarations in the staged x86-64 Linux backend."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/abi/mod.rs"
source = path.read_text()


def replace(anchor, replacement):
    global source
    if source.count(anchor) != 1:
        raise SystemExit("Unexpected interrupt ABI lowering anchor")
    source = source.replace(anchor, replacement)


# Naked definitions are emitted separately by rustc_codegen_ssa. Cranelift
# predeclares their symbols before checking the naked attribute, and its
# import path also needs a function ID to emit address relocations.
replace("""    clif_sig_from_fn_abi(
        tcx,
        default_call_conv,
        FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(inst, ty::List::empty()),
    )""", """    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(inst, ty::List::empty());
    if abi.conv == CanonAbi::Interrupt(rustc_abi::InterruptKind::X86)
        && tcx.sess.target.arch == Arch::X86_64
        && tcx.sess.target.os == rustc_target::spec::Os::Linux
    {
        if let InstanceKind::Item(id) = inst.def
            && (tcx.is_foreign_item(id)
                || tcx.codegen_instance_attrs(inst.def).flags.contains(CodegenFnAttrFlags::NAKED))
        {
            // Only a symbol identity. No CLIF body or call uses this signature.
            return Signature::new(default_call_conv);
        }
        tcx.dcx().span_fatal(
            tcx.def_span(inst.def_id()),
            "Cranelift requires a naked definition for x86-interrupt handlers",
        );
    }
    clif_sig_from_fn_abi(tcx, default_call_conv, abi)""")

# Rust already rejects calls to entry-point ABIs. Keep the backend
# fail-closed for calls from compiler-generated or custom MIR as well.
anchor = "    let is_cold = if fn_sig.abi() == ExternAbi::RustCold {"
replace(anchor, """    if fn_sig.abi() == ExternAbi::X86Interrupt {
        fx.tcx.dcx().span_fatal(source_info.span, "x86-interrupt handlers cannot be called");
    }

""" + anchor)
path.write_text(source)
