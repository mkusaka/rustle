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

# Resolve virtual tables to the same memory allocation used for MIR
# constants, including method relocations and erased trait arguments.
with source.with_name("constant.rs").open("a") as out:
    out.write("""
pub(crate) fn asm_alloc_id(tcx: TyCtxt<'_>, id: AllocId) -> AllocId {
    if let GlobalAlloc::VTable(ty, dyn_ty) = tcx.global_alloc(id) {
        tcx.vtable_allocation((ty, dyn_ty.principal().map(|principal|
            tcx.instantiate_bound_regions_with_erased(principal))))
    } else {
        id
    }
}
""")
anchor = "let alloc_id = prov.alloc_id();"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift inline assembly allocation")
text = text.replace(anchor, "let alloc_id = crate::constant::asm_alloc_id(fx.tcx, prov.alloc_id());")

# A const pointer may carry a relocation addend. Only quote the symbol.
anchor = "                        if offset != Size::ZERO {"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift const pointer lowering")
source.write_text(text.replace(anchor, """                        symbol = rustle_sym(fx.tcx, &symbol, span);
""" + anchor))

# Global and naked templates can point into promoted byte strings and
# compound constants. Emit them through the same pool as ordinary MIR.
src = source.parent
driver = src / "driver/aot.rs"
anchor = "GlobalAsmContext { tcx, global_asm: &mut module.global_asm }"
text = driver.read_text()
if text.count(anchor) != 2:
    raise SystemExit("Unexpected Cranelift global assembly contexts")
driver.write_text(text.replace(anchor, """GlobalAsmContext {
                        tcx, global_asm: &mut module.global_asm,
                        module: &mut module.module, pool: &mut constant_pool,
                    }"""))
source = src / "global_asm.rs"
text = source.read_text()


def replace(anchor, new):
    global text
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected Cranelift global assembly pointer lowering")
    text = text.replace(anchor, new)


anchor = "    pub global_asm: &'a mut String,"
replace(anchor, anchor + """
    pub module: &'a mut dyn Module,
    pub pool: &'a mut crate::constant::Pool,""")
replace("codegen_global_asm_inner(self.tcx, self.global_asm, template, operands, options);",
        """codegen_global_asm_inner(self.tcx, self.global_asm, self.module, self.pool,
                                 template, operands, options);""")
anchor = "    global_asm: &mut String,"
replace(anchor, anchor + """
    module: &mut dyn Module,
    pool: &mut crate::constant::Pool,""")
replace("let global_alloc = tcx.global_alloc(prov.alloc_id());", """let id = crate::constant::asm_alloc_id(tcx, prov.alloc_id());
                                let global_alloc = tcx.global_alloc(id);""")
start = text.index("                                let symbol = match global_alloc {")
end = text.index("                                global_asm.push_str(&escape_symbol_name", start)
replace(text[start:end], """                                let symbol = match global_alloc {
                                    GlobalAlloc::Function { instance } =>
                                        tcx.symbol_name(instance).name.to_owned(),
                                    GlobalAlloc::Static(def_id) =>
                                        tcx.symbol_name(Instance::mono(tcx, def_id)).name.to_owned(),
                                    GlobalAlloc::Memory(alloc) => {
                                        let mut cx = crate::constant::ConstantCx::from_pool(
                                            std::mem::take(pool)
                                        );
                                        let id = crate::constant::data_id_for_alloc_id(
                                            tcx, &mut cx, module, id, alloc.inner().mutability,
                                        );
                                        *pool = cx.finalize(tcx, module);
                                        module.declarations().get_data_decl(id).linkage_name(id).into_owned()
                                    }
                                    GlobalAlloc::VTable(..) | GlobalAlloc::TypeId { .. } =>
                                        tcx.dcx().span_fatal(span, "unsupported global assembly pointer"),
                                };
                                let symbol_name = if tcx.sess.target.is_like_darwin {
                                    format!("_{symbol}")
                                } else {
                                    symbol
                                };
""")
source.write_text(text)
