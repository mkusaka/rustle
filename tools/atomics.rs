fn rustle_outline_atomics(fx: &FunctionCx<'_, '_, '_>) -> bool {
    (rustle_arm64_atomic(fx) || crate::rustle_be8(fx.tcx.sess))
        && fx.tcx.sess.internal_target_features.contains(&Symbol::intern("outline-atomics"))
        && !fx.tcx.asm_target_features(fx.instance.def_id()).contains(&Symbol::intern("lse"))
}

// Compiler-builtins uses four suffixes for the AArch64 runtime helpers.
// CAS has one instruction for both outcomes, so combine the requirements
// of the success and failure paths. Sequential consistency uses acq_rel.
fn rustle_outline_order(intrinsic: Symbol, args: GenericArgs<'_>) -> (&'static str, bool) {
    use rustc_middle::ty::consts::AtomicOrdering::*;
    let order = |i| args.const_at(i).to_value().to_branch()[0].to_leaf().to_atomic_ordering();
    let (success, failure) = match intrinsic {
        sym::atomic_cxchg | sym::atomic_cxchgweak => (order(1), order(2)),
        sym::atomic_xchg => (order(1), Relaxed),
        _ => (order(2), Relaxed),
    };
    let seq = matches!(success, SeqCst) || matches!(failure, SeqCst);
    let suffix = match (success, failure) {
        (SeqCst | AcqRel, _) | (_, SeqCst) | (Release, Acquire) => "acq_rel",
        (Acquire, _) | (_, Acquire) => "acq",
        (Release, _) => "rel",
        _ => "relax",
    };
    (suffix, seq)
}

fn rustle_outline_call(
    fx: &mut FunctionCx<'_, '_, '_>,
    intrinsic: Symbol,
    args: GenericArgs<'_>,
    ptr: Value,
    expected: Option<Value>,
    value: Value,
) -> Value {
    let (op, value) = match intrinsic {
        sym::atomic_cxchg | sym::atomic_cxchgweak => ("cas", value),
        sym::atomic_xchg => ("swp", value),
        sym::atomic_xadd => ("ldadd", value),
        sym::atomic_xsub => ("ldadd", fx.bcx.ins().ineg(value)),
        sym::atomic_and => ("ldclr", fx.bcx.ins().bnot(value)),
        sym::atomic_or => ("ldset", value),
        sym::atomic_xor => ("ldeor", value),
        _ => unreachable!(),
    };
    let ty = fx.bcx.func.dfg.value_type(value);
    let (order, seq) = rustle_outline_order(intrinsic, args);
    let name = format!("__aarch64_{op}{}_{order}", ty.bytes());
    let old = if ty == types::I128 && fx.tcx.sess.target.is_like_windows {
        // Windows' generic i128 libcall adjustment uses indirect inputs
        // and a vector result. ARM64 CAS16 instead consumes x0..x4 and
        // returns the old pair in x0:x1, just like the ELF routine.
        let (a, b) = fx.bcx.ins().isplit(expected.unwrap());
        let (c, d) = fx.bcx.ins().isplit(value);
        let word = AbiParam::new(types::I64);
        let (lo, hi) = {
            let pair = fx.lib_call(&name, vec![word; 5], vec![word; 2], &[a, b, c, d, ptr]);
            (pair[0], pair[1])
        };
        fx.bcx.ins().iconcat(lo, hi)
    } else {
        let values = if let Some(old) = expected { vec![old, value, ptr] } else { vec![value, ptr] };
        let params = values.iter().map(|&v| AbiParam::new(fx.bcx.func.dfg.value_type(v))).collect();
        fx.lib_call(&name, params, vec![AbiParam::new(ty)], &values)[0]
    };
    if seq && fx.tcx.sess.target.env == rustc_target::spec::Env::Msvc {
        // MSVC follows a sequentially consistent RMW with DMB ISH.
        fx.bcx.ins().fence();
    }
    old
}

fn rustle_arm64_atomic(fx: &FunctionCx<'_, '_, '_>) -> bool {
    let target = &fx.tcx.sess.target;
    target.arch == rustc_target::spec::Arch::AArch64
        && target.endian == rustc_abi::Endian::Little
        && fx.pointer_type == types::I64
}

fn rustle_s390_atomic(fx: &FunctionCx<'_, '_, '_>) -> bool {
    fx.tcx.sess.opts.target_triple.to_string() == "s390x-unknown-linux-gnu"
}

fn rustle_rv64_libatomic(fx: &FunctionCx<'_, '_, '_>) -> bool {
    fx.tcx.sess.opts.target_triple.to_string() == "riscv64gc-unknown-linux-gnu"
}

fn rustle_x64(fx: &FunctionCx<'_, '_, '_>) -> bool {
    use rustc_target::spec::{Arch, Os};
    fx.tcx.sess.target.arch == Arch::X86_64
        && fx.tcx.sess.target.os == Os::Linux
        && fx.pointer_type == types::I64
}

fn rustle_has_cx16(fx: &FunctionCx<'_, '_, '_>) -> bool {
    // The native CLIF instruction works across x86-64 ABIs. Only the
    // handwritten fallback helper requires the Linux SysV calling convention.
    fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
        && fx.pointer_type == types::I64
        && !crate::rustle_softfloat(fx.tcx.sess)
        && fx
            .tcx
            .sess
            .internal_target_features
            .contains(&Symbol::intern("cmpxchg16b"))
}

fn rustle_local_cx16(fx: &FunctionCx<'_, '_, '_>) -> bool {
    fx.tcx.asm_target_features(fx.instance.def_id()).contains(&Symbol::intern("cmpxchg16b"))
}

// For the x86-64 fallback, require an explicit GNU libatomic request.
// The runtime selects the appropriate implementation for the host CPU.
fn rustle_libatomic(fx: &FunctionCx<'_, '_, '_>) -> bool {
    let sess = fx.tcx.sess;
    sess.target.env == rustc_target::spec::Env::Gnu
        && sess.opts.libs.iter().any(|lib| {
            lib.verbatim != Some(true) && lib.new_name.as_ref().unwrap_or(&lib.name) == "atomic"
        })
}

// stdarch's unsafe cmpxchg16b requires CPU support at the call site. Its
// helper can be monomorphized outside the target_feature function. Keep
// the instruction local to the operation on a baseline build. Enabling
// cx16 globally would change feature detection for unrelated functions.
fn rustle_compare_exchange128(
    fx: &mut FunctionCx<'_, '_, '_>,
    ptr: Value,
    expected: Value,
    replacement: Value,
) -> Value {
    if rustle_arm64_atomic(fx) {
        return fx.bcx.ins().atomic_cas(MemFlagsData::trusted(), ptr, expected, replacement);
    }
    // RV64 GNU emits a runtime reference even for standalone objects and
    // rlibs. The final consumer chooses how to supply the runtime.
    if rustle_rv64_libatomic(fx) || (!rustle_local_cx16(fx) && rustle_libatomic(fx)) {
        // The size-specific GNU runtime ABI has no weak flag. On failure
        // expected is overwritten with the observed value, and on success
        // it already contains that value. This also implements weak CAS.
        let slot = fx.create_stack_slot(16, 16);
        slot.store(fx, expected, MemFlagsData::trusted());
        let addr = slot.get_addr(fx);
        let seq_cst = fx.bcx.ins().iconst(types::I32, 5);
        let pointer = AbiParam::new(types::I64);
        let order = AbiParam::new(types::I32);
        let _ = fx.lib_call(
            "__atomic_compare_exchange_16",
            vec![pointer, pointer, AbiParam::new(types::I128), order, order],
            vec![AbiParam::new(types::I8).uext()],
            &[ptr, addr, replacement, seq_cst, seq_cst],
        );
        return slot.load(fx, types::I128, MemFlagsData::trusted());
    }

    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut hash = DefaultHasher::new();
    (&fx.symbol_name, fx.cgu_name.as_str(), fx.inline_asm_index).hash(&mut hash);
    fx.inline_asm_index += 1;
    if rustle_s390_atomic(fx) {
        // Keep 128-bit values in memory at the ABI boundary. CDSG replaces
        // the expected register pair on failure and leaves it intact on
        // success. The pointer arguments and both pairs are caller-saved.
        let name = format!("__rustle_cdsg_{:016x}", hash.finish());
        fx.inline_asm.push_str(&format!(
            r#"
.pushsection .text.{name},"ax",@progbits
.balign 2
.globl {name}
.hidden {name}
.type {name},@function
{name}:
.cfi_startproc
lmg %r0,%r1,0(%r3)
lmg %r4,%r5,0(%r4)
cdsg %r0,%r4,0(%r2)
stmg %r0,%r1,0(%r3)
br %r14
.cfi_endproc
.size {name},.-{name}
.popsection
.pushsection .note.GNU-stack,"",@progbits
.popsection
"#
        ));
        let old = fx.create_stack_slot(16, 16);
        let new = fx.create_stack_slot(16, 16);
        old.store(fx, expected, MemFlagsData::trusted());
        new.store(fx, replacement, MemFlagsData::trusted());
        let args = [ptr, old.get_addr(fx), new.get_addr(fx)];
        let _ = fx.lib_call(&name, vec![AbiParam::new(types::I64); 3], vec![], &args);
        return old.load(fx, types::I128, MemFlagsData::trusted());
    }
    let name = format!("__rustle_cx16_{:016x}", hash.finish());
    // SysV AMD64: pointer in rdi, expected in rdx:rsi, replacement in
    // r8:rcx, result in rdx:rax. Save the callee-saved rbx across the op.
    use rustc_target::spec::FramePointer;
    let sess = fx.tcx.sess;
    let framed = { sess.target.options.frame_pointer }.ratchet(sess.opts.cg.force_frame_pointers)
        == FramePointer::Always;
    let tables = sess.must_emit_unwind_tables();
    let (start, end) = if tables { (".cfi_startproc", ".cfi_endproc") } else { ("", "") };
    let (prologue, save, restore) = match (framed, tables) {
        (true, true) => (
            "pushq %rbp\n.cfi_adjust_cfa_offset 8\n.cfi_offset %rbp,-16\n\
             movq %rsp,%rbp\n.cfi_def_cfa_register %rbp\n",
            ".cfi_offset %rbx,-24",
            ".cfi_restore %rbx\npopq %rbp\n.cfi_def_cfa %rsp,8\n.cfi_restore %rbp",
        ),
        (true, false) => ("pushq %rbp\nmovq %rsp,%rbp\n", "", "popq %rbp"),
        (false, true) => (
            "",
            ".cfi_adjust_cfa_offset 8\n.cfi_offset %rbx,-16",
            ".cfi_restore %rbx\n.cfi_adjust_cfa_offset -8",
        ),
        (false, false) => ("", "", ""),
    };
    fx.inline_asm.push_str(&format!(
        r#"
.pushsection .text.{name},"ax",@progbits
.globl {name}
.hidden {name}
.type {name},@function
{name}:
.att_syntax prefix
{start}
{prologue}pushq %rbx
{save}
movq %rsi,%rax
movq %rcx,%rbx
movq %r8,%rcx
lock cmpxchg16b (%rdi)
popq %rbx
{restore}
ret
{end}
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

// The CLIF ISA is fixed for the whole crate. Use the existing SysV helper
// inside functions that opt into CX16 locally, or GNU libatomic at baseline.
// Each locked CMPXCHG16B is a full barrier and the external call clobbers
// memory. Sequential consistency is sufficient for all requested orderings.
// Like the intrinsic itself this requires 16-byte aligned, writable storage.
fn rustle_local_atomic128<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    intrinsic: Symbol,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
) {
    let ptr = codegen_operand(fx, &args[0].node).load_scalar(fx);
    let zero = type_zero_value(&mut fx.bcx, types::I128);
    if intrinsic == sym::atomic_load {
        let value = rustle_compare_exchange128(fx, ptr, zero, zero);
        ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
        return;
    }

    let operand = codegen_operand(fx, &args[1].node).load_scalar(fx);
    let retry = fx.bcx.create_block();
    let done = fx.bcx.create_block();
    let old = fx.bcx.append_block_param(retry, types::I128);
    // Begin with a guessed value. A failed compare returns the next
    // candidate without a separate non-atomic or potentially torn load.
    fx.bcx.ins().jump(retry, &[zero.into()]);
    fx.bcx.switch_to_block(retry);
    let new = match intrinsic {
        sym::atomic_store | sym::atomic_xchg => operand,
        sym::atomic_xadd => fx.bcx.ins().iadd(old, operand),
        sym::atomic_xsub => fx.bcx.ins().isub(old, operand),
        sym::atomic_and => fx.bcx.ins().band(old, operand),
        sym::atomic_or => fx.bcx.ins().bor(old, operand),
        sym::atomic_xor => fx.bcx.ins().bxor(old, operand),
        sym::atomic_nand => {
            let t = fx.bcx.ins().band(old, operand);
            fx.bcx.ins().bnot(t)
        }
        _ => {
            let cc = match intrinsic {
                sym::atomic_min => IntCC::SignedLessThan,
                sym::atomic_max => IntCC::SignedGreaterThan,
                sym::atomic_umin => IntCC::UnsignedLessThan,
                sym::atomic_umax => IntCC::UnsignedGreaterThan,
                _ => unreachable!(),
            };
            let keep = fx.bcx.ins().icmp(cc, old, operand);
            fx.bcx.ins().select(keep, old, operand)
        }
    };
    let seen = rustle_compare_exchange128(fx, ptr, old, new);
    let success = fx.bcx.ins().icmp(IntCC::Equal, old, seen);
    fx.bcx.ins().brif(success, done, &[], retry, &[seen.into()]);
    fx.bcx.seal_block(retry);
    fx.bcx.seal_block(done);
    fx.bcx.switch_to_block(done);
    if intrinsic != sym::atomic_store {
        ret.write_cvalue(fx, CValue::by_val(old, ret.layout()));
    }
}
