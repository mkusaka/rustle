// The pinned stdarch wrappers supply the target-feature contract. Scope the
// extension to this leaf so the rest of the object retains its baseline ISA.
fn rustle_rv64_zb<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    intrinsic: &str,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
    span: Span,
) {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let (opcode, extension, arity) = match intrinsic {
        "llvm.riscv.orc.b.i64" => ("orc.b", "zbb", 1),
        "llvm.riscv.clmul.i64" => ("clmul", "zbc", 2),
        "llvm.riscv.clmulh.i64" => ("clmulh", "zbc", 2),
        "llvm.riscv.clmulr.i64" => ("clmulr", "zbc", 2),
        "llvm.riscv.xperm4.i64" => ("xperm4", "zbkx", 2),
        "llvm.riscv.xperm8.i64" => ("xperm8", "zbkx", 2),
        _ => unreachable!(),
    };
    let valid = |ty: Ty<'tcx>| ty.is_integral() && fx.layout_of(ty).size.bits() == 64;
    if args.len() != arity
        || !valid(ret.layout().ty)
        || args
            .iter()
            .any(|arg| !valid(fx.monomorphize(arg.node.ty(fx.mir, fx.tcx))))
    {
        fx.tcx
            .dcx()
            .span_fatal(span, format!("invalid signature for {intrinsic}"));
    }

    let mut hash = DefaultHasher::new();
    fx.cgu_name.as_str().hash(&mut hash);
    let symbol = format!("__rustle_rv64_{opcode}_{:016x}", hash.finish());
    if fx.module.get_name(&symbol).is_none() {
        let operands = if arity == 1 { "a0, a0" } else { "a0, a0, a1" };
        let (start, end) = if fx.tcx.sess.must_emit_unwind_tables() {
            (".cfi_startproc", ".cfi_endproc")
        } else {
            ("", "")
        };
        fx.inline_asm.push_str(&format!(
            "\n.pushsection .text.{symbol},\"ax\",@progbits\n\
             .globl {symbol}\n.hidden {symbol}\n.type {symbol},@function\n\
             .p2align 2\n{symbol}:\n{start}\n\
             .option push\n.option arch, +{extension}\n\
             {opcode} {operands}\n.option pop\nret\n{end}\n\
             .size {symbol}, .-{symbol}\n.popsection\n"
        ));
    }
    let values: Vec<_> = args
        .iter()
        .map(|arg| codegen_operand(fx, &arg.node).load_scalar(fx))
        .collect();
    let abi = AbiParam::new(types::I64);
    let result = fx.lib_call(&symbol, vec![abi; arity], vec![abi], &values)[0];
    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
}
