"""Use the actual function address for Linux AOT inline asm sym operands."""

from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/inline_asm.rs"
text = source.read_text()
anchor = """                    if FullyMonomorphizedLayoutCx(fx.tcx)
                        .fn_abi_of_instance(instance, ty::List::empty())
                        .conv
                        == CanonAbi::Custom"""
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift inline asm function operand")
replacement = """                    // The ELF alias pass resolves CGU-local symbols. A callable
                    // wrapper would change the address and lose variadic arguments.
                    let direct = fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
                        && fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
                        && fx.cgu_name != rustc_span::sym::dummy_cgu_name;
                    if direct || FullyMonomorphizedLayoutCx(fx.tcx)
                        .fn_abi_of_instance(instance, ty::List::empty())
                        .conv
                        == CanonAbi::Custom"""
source.write_text(text.replace(anchor, replacement))
