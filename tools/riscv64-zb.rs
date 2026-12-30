// The pinned stdarch wrappers supply the target-feature contract. Scope the
// extension to this leaf so the rest of the object retains its baseline ISA.
fn rustle_rv64_scalar<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    intrinsic: &str,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
    span: Span,
) {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let (opcode, extension, width, arity) = match intrinsic {
        "llvm.riscv.orc.b.i64" => ("orc.b", "zbb", 64, 1),
        "llvm.riscv.clmul.i64" => ("clmul", "zbc", 64, 2),
        "llvm.riscv.clmulh.i64" => ("clmulh", "zbc", 64, 2),
        "llvm.riscv.clmulr.i64" => ("clmulr", "zbc", 64, 2),
        "llvm.riscv.xperm4.i64" => ("xperm4", "zbkx", 64, 2),
        "llvm.riscv.xperm8.i64" => ("xperm8", "zbkx", 64, 2),
        "llvm.riscv.aes64es" => ("aes64es", "zkne", 64, 2),
        "llvm.riscv.aes64esm" => ("aes64esm", "zkne", 64, 2),
        "llvm.riscv.aes64ds" => ("aes64ds", "zknd", 64, 2),
        "llvm.riscv.aes64dsm" => ("aes64dsm", "zknd", 64, 2),
        "llvm.riscv.aes64im" => ("aes64im", "zknd", 64, 1),
        "llvm.riscv.sha256sig0" => ("sha256sig0", "zknh", 32, 1),
        "llvm.riscv.sha256sig1" => ("sha256sig1", "zknh", 32, 1),
        "llvm.riscv.sha256sum0" => ("sha256sum0", "zknh", 32, 1),
        "llvm.riscv.sha256sum1" => ("sha256sum1", "zknh", 32, 1),
        "llvm.riscv.sha512sig0" => ("sha512sig0", "zknh", 64, 1),
        "llvm.riscv.sha512sig1" => ("sha512sig1", "zknh", 64, 1),
        "llvm.riscv.sha512sum0" => ("sha512sum0", "zknh", 64, 1),
        "llvm.riscv.sha512sum1" => ("sha512sum1", "zknh", 64, 1),
        "llvm.riscv.sm3p0" => ("sm3p0", "zksh", 32, 1),
        "llvm.riscv.sm3p1" => ("sm3p1", "zksh", 32, 1),
        "llvm.riscv.sm4ed" => ("sm4ed", "zksed", 32, 3),
        "llvm.riscv.sm4ks" => ("sm4ks", "zksed", 32, 3),
        _ => unreachable!(),
    };
    let valid = |ty: Ty<'tcx>| ty.is_integral() && fx.layout_of(ty).size.bits() == width;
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

    // The third SM4 operand is a two-bit instruction field. Include it
    // in the symbol identity, but never pass it in an argument register.
    let selector = if arity == 3 {
        let immediate = crate::constant::mir_operand_get_const_val(fx, &args[2].node)
            .map(|n| n.to_u32())
            .filter(|&n| n < 4)
            .unwrap_or_else(|| fx.tcx.dcx().span_fatal(span,
                format!("{intrinsic} requires a constant byte selector in 0..=3")));
        Some(immediate)
    } else {
        None
    };
    let registers = arity.min(2);
    let mut hash = DefaultHasher::new();
    selector.hash(&mut hash);
    fx.cgu_name.as_str().hash(&mut hash);
    let symbol = format!("__rustle_rv64_{opcode}_{:016x}", hash.finish());
    if fx.module.get_name(&symbol).is_none() {
        let operands = match selector {
            Some(n) => format!("a0, a0, a1, {n}"),
            None if registers == 1 => "a0, a0".to_owned(),
            None => "a0, a0, a1".to_owned(),
        };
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
    let values: Vec<_> = args[..registers]
        .iter()
        .map(|arg| codegen_operand(fx, &arg.node).load_scalar(fx))
        .collect();
    let ty = if width == 32 { types::I32 } else { types::I64 };
    let abi = crate::abi::lib_call_arg_param(fx.tcx, ty, true);
    let result = fx.lib_call(&symbol, vec![abi; registers], vec![abi], &values)[0];
    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
}
