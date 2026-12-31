// Byte transfers shared by Rust's volatile intrinsics and the direct
// opaque-pointer LLVM declarations. Keep a zero-length transfer a no-op
// even for null or unaligned pointers, without passing either to libc.
pub(crate) enum RustleMemory {
    Fill,
    Copy,
    Move,
}

fn rustle_memory_bytes(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: RustleMemory,
    dst: Value,
    src: Value,
    bytes: Value,
) {
    use crate::inline_asm::{CInlineAsmOperand, codegen_inline_asm_inner};
    use rustc_ast::ast::{InlineAsmOptions, InlineAsmTemplatePiece};
    use rustc_target::asm::{InlineAsmReg, InlineAsmRegOrRegClass, X86InlineAsmReg as Reg};

    let input = |r, value| CInlineAsmOperand::In {
        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)),
        value,
    };
    let (source, asm) = match op {
        RustleMemory::Fill => (Reg::ax, "rep stosb"),
        RustleMemory::Copy => (Reg::si, "rep movsb"),
        // Copy backwards when dst is above src without changing DF.
        RustleMemory::Move => (
            Reg::si,
            "test rcx, rcx\njz 4f\ncmp rdi, rsi\njbe 3f\n\
             2:\nmov al, [rsi+rcx-1]\nmov [rdi+rcx-1], al\ndec rcx\njnz 2b\njmp 4f\n\
             3:\nrep movsb\n4:",
        ),
    };
    codegen_inline_asm_inner(
        fx,
        &[InlineAsmTemplatePiece::String(asm.to_owned().into())],
        &[input(Reg::cx, bytes), input(Reg::di, dst), input(source, src)],
        InlineAsmOptions::NOSTACK,
    );
}

fn rustle_direct_memory<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    intrinsic: &str,
    args: &[Spanned<mir::Operand<'tcx>>],
    ret: CPlace<'tcx>,
    span: Span,
) {
    let tcx = fx.tcx;
    let invalid = || -> ! {
        tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"))
    };
    let [dst, src, len, flag] = args else { invalid() };
    let (name, suffix) = intrinsic.rsplit_once('.').unwrap();
    let atomic = name.contains(".element.unordered.atomic.");
    let op = match name {
        "llvm.memset.p0" | "llvm.memset.inline.p0"
        | "llvm.memset.element.unordered.atomic.p0" => RustleMemory::Fill,
        "llvm.memcpy.p0.p0" | "llvm.memcpy.inline.p0.p0"
        | "llvm.memcpy.element.unordered.atomic.p0.p0" => RustleMemory::Copy,
        "llvm.memmove.p0.p0" | "llvm.memmove.element.unordered.atomic.p0.p0" => RustleMemory::Move,
        _ => invalid(),
    };
    let dst_ty = fx.monomorphize(dst.node.ty(fx.mir, tcx));
    let src_ty = fx.monomorphize(src.node.ty(fx.mir, tcx));
    let len_ty = fx.monomorphize(len.node.ty(fx.mir, tcx));
    let thin_ptr = |ty: Ty<'tcx>| ty.is_raw_ptr() && fx.layout_of(ty).size.bytes() == 8;
    let valid_src = match op {
        RustleMemory::Fill => src_ty.is_integral() && fx.layout_of(src_ty).size.bytes() == 1,
        _ => thin_ptr(src_ty),
    };
    let bits = if suffix == "i32" { 32 } else { 64 };
    if !ret.layout().ty.is_unit()
        || !thin_ptr(dst_ty)
        || !valid_src
        || !len_ty.is_integral()
        || fx.layout_of(len_ty).size.bits() != bits
    {
        invalid();
    }
    if atomic {
        let width_ty = fx.monomorphize(flag.node.ty(fx.mir, tcx));
        if !width_ty.is_integral() || fx.layout_of(width_ty).size.bits() != 32 {
            invalid();
        }
        // Require a MIR immediate. The fallback search for a local's
        // defining assignment cannot exclude writes through aliases.
        let width = flag.node.constant()
            .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
            .map(|v| v.to_u32());
        let ty = match width {
            Some(1) => types::I8,
            Some(2) => types::I16,
            Some(4) => types::I32,
            Some(8) => types::I64,
            _ => tcx.dcx().span_fatal(span, format!(
                "{intrinsic} requires a constant element size of 1, 2, 4 or 8 bytes"
            )),
        };
        let dst = codegen_operand(fx, &dst.node).load_scalar(fx);
        let src = codegen_operand(fx, &src.node).load_scalar(fx);
        let len = codegen_operand(fx, &len.node).load_scalar(fx);
        let bytes = clif_intcast(fx, len, types::I64, false);
        rustle_atomic_memory(fx, op, dst, src, bytes, ty);
        return;
    }
    if !flag.node.ty(fx.mir, tcx).is_bool() || flag.node.constant().is_none() {
        invalid();
    }
    if name.contains(".inline.") {
        // These declarations prohibit calls, including the assembler
        // wrappers used below. Only lower constants with a bounded expansion.
        let Some(count) = len.node.constant()
            .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
        else {
            tcx.dcx().span_fatal(span, format!("{intrinsic} requires a constant length"));
        };
        let bytes = if bits == 32 { u64::from(count.to_u32()) } else { count.to_u64() };
        if bytes == 0 {
            return;
        }
        let Some(flag) = crate::constant::mir_operand_get_const_val(fx, &flag.node) else {
            invalid();
        };
        let dst = codegen_operand(fx, &dst.node).load_scalar(fx);
        let src = codegen_operand(fx, &src.node).load_scalar(fx);
        rustle_inline_memory(fx, op, dst, src, bytes, flag.to_u8() != 0);
        return;
    }
    let dst = codegen_operand(fx, &dst.node).load_scalar(fx);
    let src = codegen_operand(fx, &src.node).load_scalar(fx);
    let len = codegen_operand(fx, &len.node).load_scalar(fx);
    let bytes = clif_intcast(fx, len, types::I64, false);
    // Both values of the volatile immediate use the same side-effecting
    // assembly. No optimization can remove or merge volatile transfers.
    if rustle_arm_memory_target(fx) {
        rustle_arm_memory_bytes(fx, op, dst, src, bytes);
    } else {
        rustle_memory_bytes(fx, op, dst, src, bytes);
    }
}

fn rustle_inline_memory(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: RustleMemory,
    mut dst: Value,
    mut src: Value,
    mut bytes: u64,
    volatile: bool,
) {
    let fill = match op {
        RustleMemory::Fill => true,
        RustleMemory::Copy => false,
        RustleMemory::Move => unreachable!(),
    };
    // Bound code size regardless of the length immediate. Count bytes
    // modulo the pointer width and stop at equality, even for a high-bit
    // length. The caller already removed zero-length operations.
    // ARM64 byte loops do not require unaligned SIMD or a helper call.
    // In particular they also work with the soft-float calling convention.
    let bytewise = volatile || rustle_arm_memory_target(fx);
    if bytewise || bytes > 64 {
        let stride = if bytewise { 1 } else { 16 };
        let end = bytes - bytes % stride;
        let limit = fx.bcx.ins().iconst(types::I64, end as i64);
        let zero = fx.bcx.ins().iconst(types::I64, 0);
        let pattern = if fill && !bytewise {
            fx.bcx.ins().splat(types::I8X16, src)
        } else {
            src
        };
        let body = fx.bcx.create_block();
        let done = fx.bcx.create_block();
        let offset = fx.bcx.append_block_param(body, types::I64);
        fx.bcx.ins().jump(body, &[zero.into()]);
        fx.bcx.switch_to_block(body);
        let to = fx.bcx.ins().iadd(dst, offset);
        // CLIF has no volatile flag. On the pinned x64 backend these
        // side-effecting i8 atomics lower to a byte load and a byte store
        // followed by mfence. ARM64 uses byte acquire/release operations.
        // Both are stronger than volatile without widening, eliding or
        // introducing a read of the destination.
        let value = if fill {
            pattern
        } else {
            let from = fx.bcx.ins().iadd(src, offset);
            if volatile {
                fx.bcx.ins().atomic_load(types::I8, MemFlagsData::new(), from)
            } else if bytewise {
                fx.bcx.ins().load(types::I8, MemFlagsData::new(), from, 0)
            } else {
                fx.bcx.ins().load(types::I8X16, MemFlagsData::new(), from, 0)
            }
        };
        if volatile {
            fx.bcx.ins().atomic_store(MemFlagsData::new(), value, to);
        } else {
            fx.bcx.ins().store(MemFlagsData::new(), value, to, 0);
        }
        let next = fx.bcx.ins().iadd_imm_u(offset, stride as i64);
        let finished = fx.bcx.ins().icmp(IntCC::Equal, next, limit);
        fx.bcx.ins().brif(finished, done, &[], body, &[next.into()]);
        fx.bcx.seal_block(body);
        fx.bcx.seal_block(done);
        fx.bcx.switch_to_block(done);
        bytes -= end;
        if bytes == 0 {
            return;
        }
        dst = fx.bcx.ins().iadd(dst, limit);
        if !fill {
            src = fx.bcx.ins().iadd(src, limit);
        }
    }
    if fill {
        crate::base::rustle_inline_fill(fx, dst, src, bytes);
    } else {
        // Unaligned, nonoverlapping regions with an exact-width tail.
        let mut offset = 0i32;
        for ty in [types::I8X16, types::I64, types::I32, types::I16, types::I8] {
            let width = ty.bytes() as i32;
            while offset + width <= bytes as i32 {
                let value = fx.bcx.ins().load(ty, MemFlagsData::new(), src, offset);
                fx.bcx.ins().store(MemFlagsData::new(), value, dst, offset);
                offset += width;
            }
        }
    }
}

// Element-wise atomics have a stronger contract than byte transfers. Use
// exactly one CLIF atomic operation per element per side. CLIF's ordering
// is stronger than unordered, and requires no LLVM runtime helper.
fn rustle_atomic_memory(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: RustleMemory,
    dst: Value,
    src: Value,
    bytes: Value,
    ty: cranelift_codegen::ir::Type,
) {
    let width = i64::from(ty.bytes());
    let zero = fx.bcx.ins().iconst(types::I64, 0);
    let stride = fx.bcx.ins().iconst(types::I64, width);
    let empty = fx.bcx.ins().icmp(IntCC::Equal, bytes, zero);
    let fill = matches!(op, RustleMemory::Fill);
    if width > 1 {
        // A bad length would otherwise wrap around and run forever.
        // Raw Rust pointers do not carry LLVM's required align attribute.
        let mut check = fx.bcx.ins().bor(bytes, dst);
        if !fill {
            check = fx.bcx.ins().bor(check, src);
        }
        let mask = fx.bcx.ins().iconst(types::I64, width - 1);
        let bad = fx.bcx.ins().band(check, mask);
        // A zero-length transfer never accesses either pointer.
        let bad = fx.bcx.ins().select(empty, zero, bad);
        fx.bcx.ins().trapnz(bad, TrapCode::user(1).unwrap());
    }
    let pattern = if fill && width > 1 {
        let byte = clif_intcast(fx, src, types::I64, false);
        let ones = fx.bcx.ins().iconst(types::I64, 0x0101010101010101);
        let repeated = fx.bcx.ins().imul(byte, ones);
        clif_intcast(fx, repeated, ty, false)
    } else {
        src
    };
    let reverse = if matches!(op, RustleMemory::Move) {
        let backwards = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, dst, src);
        Some((backwards, fx.bcx.ins().isub(bytes, stride)))
    } else {
        None
    };
    let body = fx.bcx.create_block();
    let done = fx.bcx.create_block();
    let index = fx.bcx.append_block_param(body, types::I64);
    fx.bcx.ins().brif(empty, done, &[], body, &[zero.into()]);
    fx.bcx.switch_to_block(body);
    let offset = if let Some((backwards, last)) = reverse {
        let descending = fx.bcx.ins().isub(last, index);
        fx.bcx.ins().select(backwards, descending, index)
    } else {
        index
    };
    let value = if fill {
        pattern
    } else {
        let from = fx.bcx.ins().iadd(src, offset);
        fx.bcx.ins().atomic_load(ty, MemFlagsData::new(), from)
    };
    let to = fx.bcx.ins().iadd(dst, offset);
    fx.bcx.ins().atomic_store(MemFlagsData::new(), value, to);
    let next = fx.bcx.ins().iadd(index, stride);
    let finished = fx.bcx.ins().icmp(IntCC::Equal, next, bytes);
    fx.bcx.ins().brif(finished, done, &[], body, &[next.into()]);
    fx.bcx.seal_block(body);
    fx.bcx.seal_block(done);
    fx.bcx.switch_to_block(done);
}

fn rustle_rv64_volatile_call(fx: &mut FunctionCx<'_, '_, '_>, code: &[u32], args: &[Value]) {
    let mut sig = Signature::new(fx.target_config.default_call_conv);
    for _ in args {
        sig.params.push(AbiParam::new(types::I64));
    }
    let bytes: Vec<_> = code.iter().copied().flat_map(u32::to_le_bytes).collect();
    let id = fx.module.declare_anonymous_function(&sig).unwrap();
    fx.module.define_function_bytes(id, 4, &bytes, &[]).unwrap();
    let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
    fx.bcx.ins().call(callee, args);
}

// a0 = destination, a1 = source, a2 = length. The first entry handles
// overlap. Enter at word 11 for disjoint ranges with ascending accesses.
const RUSTLE_RV64_MOVE: [u32; 19] = [
    0x04060463, // beqz a2, done
    0x02a5f663, // bgeu a1, a0, forward
    0x00c50533, // add a0, a0, a2
    0x00c585b3, // add a1, a1, a2
    0xfff5c283, // reverse: lbu t0, -1(a1)
    0xfe550fa3, // sb t0, -1(a0)
    0xfff50513, // addi a0, a0, -1
    0xfff58593, // addi a1, a1, -1
    0xfff60613, // addi a2, a2, -1
    0xfe0616e3, // bnez a2, reverse
    0x00008067, // ret
    0x00060e63, // copy: beqz a2, done
    0x0005c283, // forward: lbu t0, 0(a1)
    0x00550023, // sb t0, 0(a0)
    0x00150513, // addi a0, a0, 1
    0x00158593, // addi a1, a1, 1
    0xfff60613, // addi a2, a2, -1
    0xfe0616e3, // bnez a2, forward
    0x00008067, // done: ret
];


pub(crate) fn rustle_arm_memory_target(fx: &FunctionCx<'_, '_, '_>) -> bool {
    fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
        && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
        && fx.pointer_type == types::I64
}

pub(crate) fn rustle_arm_builtin(fx: &FunctionCx<'_, '_, '_>) -> bool {
    rustle_arm_memory_target(fx) && fx.tcx.is_compiler_builtins(LOCAL_CRATE)
}

// The ordinary small copy and move intrinsics share this path. Keep all
// source bytes in SSA values until the final write phase for overlapping moves.
pub(crate) fn rustle_arm_small_copy(
    fx: &mut FunctionCx<'_, '_, '_>,
    dst: Value,
    src: Value,
    size: u64,
) {
    if size == 0 {
        return;
    }
    let flags = MemFlagsData::new();
    if Pointer::rustle_strict_scalar(fx, types::I64, flags) {
        Pointer::rustle_strict_copy(fx, src, dst, size, flags);
        return;
    }
    let mut chunks = smallvec::SmallVec::<[(Value, i32); 8]>::new();
    let mut offset = 0;
    for ty in [types::I64, types::I32, types::I16, types::I8] {
        while offset + ty.bytes() as i32 <= size as i32 {
            chunks.push((fx.bcx.ins().load(ty, flags, src, offset), offset));
            offset += ty.bytes() as i32;
        }
    }
    for (value, offset) in chunks {
        fx.bcx.ins().store(flags, value, dst, offset);
    }
}

// Volatile operations and compiler-builtins must never recurse through
// a platform memcpy, memmove or memset.
pub(crate) fn rustle_arm_memory_bytes(
    fx: &mut FunctionCx<'_, '_, '_>,
    op: RustleMemory,
    dst: Value,
    src: Value,
    size: Value,
) {
    let mut sig = Signature::new(fx.target_config.default_call_conv);
    for arg in [dst, src, size] {
        sig.params.push(AbiParam::new(fx.bcx.func.dfg.value_type(arg)));
    }

    // x0 destination, x1 source (w1 fill byte), x2 byte count.
    // Walk backwards only when the start of dst overlaps src
    // at a positive offset. Both loops access each byte once.
    let mut code = vec![0xd503_245f_u32]; // bti c
    if matches!(op, RustleMemory::Fill) {
        code.extend_from_slice(&[
            0xb400_0082, // cbz x2, done
            0x3800_1401, // fill: strb w1, [x0], #1
            0xf100_0442, // subs x2, x2, #1
            0x54ff_ffc1, // b.ne fill
        ]);
    } else {
        if matches!(op, RustleMemory::Move) {
            code.extend_from_slice(&[
                0xb400_0222, // cbz x2, done
                0xeb01_001f, // cmp x0, x1
                0x5400_0169, // b.ls forward
                0xcb01_0003, // sub x3, x0, x1
                0xeb02_007f, // cmp x3, x2
                0x5400_0102, // b.hs forward
                0x8b02_0021, // add x1, x1, x2
                0x8b02_0000, // add x0, x0, x2
                0x385f_fc23, // back: ldrb w3, [x1, #-1]!
                0x381f_fc03, // strb w3, [x0, #-1]!
                0xf100_0442, // subs x2, x2, #1
                0x54ff_ffa1, // b.ne back
                0xd65f_03c0, // ret
            ]);
        } else {
            code.push(0xb400_00a2); // cbz x2, done
        }
        code.extend_from_slice(&[
            0x3840_1423, // forward: ldrb w3, [x1], #1
            0x3800_1403, // strb w3, [x0], #1
            0xf100_0442, // subs x2, x2, #1
            0x54ff_ffa1, // b.ne forward
        ]);
    }
    code.push(0xd65f_03c0); // done: ret
    let bytes: Vec<_> = code.into_iter().flat_map(u32::to_le_bytes).collect();
    let id = fx.module.declare_anonymous_function(&sig).unwrap();
    fx.module.define_function_bytes(id, 4, &bytes, &[]).unwrap();
    let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
    fx.bcx.ins().call(callee, &[dst, src, size]);
}

// Never call memcmp from the compiler-builtins crate that may define it.
// Subtract zero-extended bytes so that the sign reflects unsigned ordering.
fn rustle_builtin_compare(fx: &mut FunctionCx<'_, '_, '_>, args: &[Value; 3]) -> Value {
    let [left, right, bytes] = *args;
    let body = fx.bcx.create_block();
    let done = fx.bcx.create_block();
    let index = fx.bcx.append_block_param(body, types::I64);
    let result = fx.bcx.append_block_param(done, types::I32);
    let zero = fx.bcx.ins().iconst(types::I64, 0);
    let equal = fx.bcx.ins().iconst(types::I32, 0);
    let empty = fx.bcx.ins().icmp(IntCC::Equal, bytes, zero);
    fx.bcx.ins().brif(empty, done, &[equal.into()], body, &[zero.into()]);

    fx.bcx.switch_to_block(body);
    let a = fx.bcx.ins().iadd(left, index);
    let b = fx.bcx.ins().iadd(right, index);
    let a = fx.bcx.ins().load(types::I8, MemFlagsData::new(), a, 0);
    let b = fx.bcx.ins().load(types::I8, MemFlagsData::new(), b, 0);
    let a = fx.bcx.ins().uextend(types::I32, a);
    let b = fx.bcx.ins().uextend(types::I32, b);
    let diff = fx.bcx.ins().isub(a, b);
    let next = fx.bcx.ins().iadd_imm_u(index, 1);
    let last = fx.bcx.ins().icmp(IntCC::Equal, next, bytes);
    let changed = fx.bcx.ins().icmp(IntCC::NotEqual, diff, equal);
    let finished = fx.bcx.ins().bor(last, changed);
    fx.bcx.ins().brif(finished, done, &[diff.into()], body, &[next.into()]);
    fx.bcx.seal_block(body);
    fx.bcx.seal_block(done);
    fx.bcx.switch_to_block(done);
    result
}
