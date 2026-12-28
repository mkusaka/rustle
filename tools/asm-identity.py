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
text = text.replace(anchor, replacement)

# Match global_asm's symbol escaping. An unquoted dash denotes subtraction
# in GAS and an equals sign can turn a symbol into an assignment.
for expr in ("symbol.name", "fx.tcx.symbol_name(instance).name"):
    operand = "CInlineAsmOperand::Symbol { symbol: " + expr + ".to_owned() }"
    if text.count(operand) != 1:
        raise SystemExit("Unexpected Cranelift asm symbol spelling")
    text = text.replace(operand,
        "CInlineAsmOperand::Symbol { symbol: rustle_sym(fx.tcx, " + expr + ", span) }")

# An exported function can also contain inline asm. Its wrapper and the
# local labels derived from it must be valid assembler identifiers.
anchor = "    let generated_asm = asm_gen.generate_asm_wrapper(&asm_name);"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift wrapper name")
text = text.replace(anchor, """    let asm_name = if fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
        && fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
        && (asm_name.as_bytes()[0].is_ascii_digit()
            || asm_name.bytes().any(|b| !b.is_ascii_alphanumeric() && !matches!(b, b'_' | b'.')))
    {
        use std::hash::{DefaultHasher, Hash, Hasher};
        let mut hash = DefaultHasher::new();
        asm_name.hash(&mut hash);
        format!("__rustle_inline_{:016x}", hash.finish())
    } else {
        asm_name
    };
""" + anchor)
text += """
fn rustle_sym(tcx: TyCtxt<'_>, symbol: &str, span: Span) -> String {
    if tcx.sess.target.os == rustc_target::spec::Os::Linux
        && tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
    {
        rustc_codegen_ssa::back::symbol_export::escape_symbol_name(tcx, symbol, span)
    } else {
        symbol.to_owned()
    }
}
"""
source.write_text(text)
