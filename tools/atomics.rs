fn rustle_x64(fx: &FunctionCx<'_, '_, '_>) -> bool {
    use rustc_target::spec::{Arch, Os};
    fx.tcx.sess.target.arch == Arch::X86_64
        && fx.tcx.sess.target.os == Os::Linux
        && fx.pointer_type == types::I64
}

fn rustle_has_cx16(fx: &FunctionCx<'_, '_, '_>) -> bool {
    rustle_x64(fx)
        && fx
            .tcx
            .sess
            .internal_target_features
            .contains(&Symbol::intern("cmpxchg16b"))
}

// stdarch's unsafe cmpxchg16b requires CPU support at the call site. Its
// helper can be monomorphized outside the target_feature function. Keep
// the instruction local to the operation on a baseline build. Enabling
// cx16 globally would change feature detection for unrelated functions.
fn rustle_cmpxchg16b(
    fx: &mut FunctionCx<'_, '_, '_>,
    ptr: Value,
    expected: Value,
    replacement: Value,
) -> Value {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut hash = DefaultHasher::new();
    (&fx.symbol_name, fx.cgu_name.as_str(), fx.inline_asm_index).hash(&mut hash);
    fx.inline_asm_index += 1;
    let name = format!("__rustle_cx16_{:016x}", hash.finish());
    // SysV AMD64: pointer in rdi, expected in rdx:rsi, replacement in
    // r8:rcx, result in rdx:rax. Save the callee-saved rbx across the op.
    fx.inline_asm.push_str(&format!(
        r#"
.pushsection .text.{name},"ax",@progbits
.globl {name}
.hidden {name}
.type {name},@function
{name}:
.att_syntax prefix
.cfi_startproc
pushq %rbx
.cfi_adjust_cfa_offset 8
.cfi_offset %rbx,-16
movq %rsi,%rax
movq %rcx,%rbx
movq %r8,%rcx
lock cmpxchg16b (%rdi)
popq %rbx
.cfi_restore %rbx
.cfi_adjust_cfa_offset -8
ret
.cfi_endproc
.size {name},.-{name}
.popsection
"#
    ));
    let wide = AbiParam::new(types::I128);
    fx.lib_call(
        &name,
        vec![AbiParam::new(types::I64), wide, wide],
        vec![wide],
        &[ptr, expected, replacement],
    )[0]
}
