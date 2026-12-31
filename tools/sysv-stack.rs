// Rustc classifies aggregates, but CLIF StructArgument records only a byte
// count. Restore aggregate alignment on the SysV stack. Also avoid consuming
// R9 for an i128 which cannot fit in the last remaining integer register.
#[derive(Clone, Copy)]
enum RustleStackFix {
    Pad(u32),
    SkipWord,
    FloatBits(Type),
    SkipV,
    PackF32,
    DarwinWideMember,
    DarwinHalf { bfloat: bool },
    PackFields(usize, Type),
    StackWord(Type),
    ZShort,
    ZMoveFp(usize),
    MemoryI128,
    Wide,
    WideStack(u32),
}

// AAPCS64 Stage C assigns a small composite to consecutive registers
// only if the whole value fits. CLIF sees the two halves as separate
// arguments after rustc's Cast lowering. A dummy argument consumes x7
// so both halves and any following GPR arguments use the stack. For
// i128 this also prevents reusing x7 for the next argument after a spill.
fn aarch64_gp_fixes<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    fixes: &mut Vec<(usize, RustleStackFix)>,
) {
    // The indirect result uses x8, outside the ordinary argument bank.
    let mut index = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
    let mut gp = 0;
    for (ordinal, arg) in abi.args.iter().enumerate() {
        if abi.c_variadic && tcx.sess.target.is_like_darwin && ordinal >= abi.fixed_count as usize {
            break;
        }
        let params = arg.get_abi_param(tcx);
        let composite = matches!(arg.mode, PassMode::Cast { .. })
            && params.len() == 2 && params.iter().all(|p| p.value_type.is_int());
        // For variadic Windows ARM64 calls the pinned compiler uses
        // consecutive GPRs for a double HFA. Singles may split at x7.
        let double_hfa = abi.c_variadic && tcx.sess.target.is_like_windows
            && matches!(arg.mode, PassMode::Cast { .. })
            && aarch64_hfa_params(&params) && params[0].value_type == types::F64;
        if (composite || double_hfa) && gp + params.len() > 8 {
            for _ in gp..8 {
                fixes.push((index, RustleStackFix::SkipWord));
            }
            return;
        }
        for p in params {
            if p.value_type == types::I128 {
                if gp == 7 {
                    fixes.push((index, RustleStackFix::SkipWord));
                    return;
                }
                if !tcx.sess.target.is_like_darwin {
                    gp += gp % 2;
                }
                gp += 2;
            } else if p.value_type.is_int()
                || (abi.c_variadic && tcx.sess.target.is_like_windows
                    && !matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. })
                    && matches!(p.value_type, types::F32 | types::F64))
            {
                gp += 1;
            }
            if gp >= 8 {
                return;
            }
            index += 1;
        }
    }
}

fn rustle_stack_fixes<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
) -> (Vec<(usize, RustleStackFix)>, u64, WideAbi) {
    let mut plan = WideAbi::default();
    let mut alignment = 16;
    let mut fixes = Vec::new();
    if tcx.sess.target.arch == Arch::S390x && tcx.sess.target.os == rustc_target::spec::Os::Linux
        && abi.conv == CanonAbi::C && !abi.c_variadic
    {
        rustle_z_spills(tcx, abi, &mut fixes);
        return (fixes, alignment, plan);
    }
    if crate::rustle_be8(tcx.sess) {
        // Narrow stack arguments are right-justified in eight-byte
        // AAPCS64 slots on BE8. Pass a whole word and discard the
        // unspecified high bits on entry. For an f16b or f32 spill, keep a
        // floating-point carrier so it cannot consume a free GPR.
        // A two-word record cannot straddle x7 and the stack. The
        // skipped x7 is only needed at the original register boundary,
        // so any following narrow integer still counts as a spill.
        if abi.conv == CanonAbi::C && !crate::rustle_be8_strict(tcx.sess) {
            aarch64_gp_fixes(tcx, abi, &mut fixes);
        }
        let (mut gp, mut fp, mut index) = (0, 0, 0);
        for arg in abi.args.iter() {
            let params = arg.get_abi_param(tcx);
            let n = params.len();
            if matches!(arg.mode, PassMode::Cast { .. }) && rustle_be8_hfa(&params)
                && fp + n > 8
            {
                // Exhaust the SIMD bank before spilling the entire record.
                // Unlike scalar spills, the last odd single is at offset
                // zero in its word, with padding after the final field.
                for _ in fp..8 {
                    fixes.push((index, RustleStackFix::SkipV));
                }
                fp = 8;
                if params[0].value_type == types::F16 {
                    fixes.push((index, RustleStackFix::PackFields(n, types::F16)));
                } else if params[0].value_type == types::F32 {
                    for start in (0..n).step_by(2) {
                        fixes.push((index + start, RustleStackFix::PackFields((n - start).min(2), types::F32)));
                    }
                }
                index += n;
                continue;
            }
            for param in params {
                let bank = if param.value_type.is_float() { &mut fp } else { &mut gp };
                *bank += 1;
                if *bank > 8 && param.value_type.bytes() < 8 {
                    fixes.push((index, RustleStackFix::StackWord(param.value_type)));
                }
                index += 1;
            }
        }
        fixes.sort_by_key(|&(index, _)| index);
        return (fixes, alignment, plan);
    }
    // On RV64 rust-preserve-none uses the default calling convention
    // in both backends, including LP64D floating-point overflow.
    if tcx.sess.target.arch == Arch::RiscV64
        && matches!(abi.conv, CanonAbi::C | CanonAbi::Rust | CanonAbi::RustCold | CanonAbi::RustPreserveNone)
    {
        riscv64_stack_fixes(tcx, abi, &mut fixes);
    }
    if tcx.sess.target.arch == Arch::AArch64 && abi.conv == CanonAbi::C && abi.c_variadic
        && (tcx.sess.target.is_like_windows || tcx.sess.target.is_like_darwin
            || crate::rustle_elf_aapcs64(&tcx.sess.target))
    {
        aarch64_gp_fixes(tcx, abi, &mut fixes);
        if tcx.sess.target.is_like_windows {
            // Windows variadic calls pass singles and doubles in integer
            // slots. Use the same bitcasts on entry and exit. At a shared
            // index the GPR fillers must be removed before decoding.
            let mut index = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
            let mut fp = 0;
            for arg in abi.args.iter() {
                let params = arg.get_abi_param(tcx);
                // A named homogeneous quad or vector record is indivisible.
                // If it straddles v7, exhaust the SIMD bank first. Ordinary
                // f32 and f64 arguments count against the GPR bank instead.
                if fp < 8 && fp + params.len() > 8
                    && matches!(arg.mode, PassMode::Cast { .. })
                    && (aarch64_quad_hfa(tcx, arg, &params, true)
                        || aarch64_hva(tcx, arg, &params, true))
                {
                    for _ in fp..8 {
                        fixes.push((index, RustleStackFix::SkipV));
                    }
                    fp = 8;
                }
                for param in params {
                    // A one-lane D vector uses F64, even inside a
                    // transparent wrapper. It still consumes a SIMD slot.
                    if !matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. })
                        && matches!(param.value_type, types::F32 | types::F64)
                    {
                        fixes.push((index, RustleStackFix::FloatBits(param.value_type)));
                    } else if rustle_windows_simd_slot(param.value_type) {
                        fp += 1;
                    }
                    index += 1;
                }
            }
        } else {
            aarch64_hfa_fixes(tcx, abi, &mut fixes);
        }
        fixes.sort_by_key(|&(index, _)| index);
    }
    if tcx.sess.target.arch == Arch::AArch64 && abi.conv == CanonAbi::C && !abi.c_variadic
    {
        aarch64_gp_fixes(tcx, abi, &mut fixes);
        aarch64_hfa_fixes(tcx, abi, &mut fixes);
        // Every index refers to the original, flattened arguments. SkipV
        // must precede PackF32 at a shared index during entry decoding.
        fixes.sort_by_key(|&(index, _)| index);
    }
    let linux = tcx.sess.target.os == rustc_target::spec::Os::Linux;
    // Explicit sysv64 keeps its own canonical ABI on native SysV hosts.
    let local_sysv = rustle_local_sysv(tcx)
        && matches!(abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::SysV64));
    if tcx.sess.target.arch != Arch::X86_64
        || (!linux && !local_sysv)
        || tcx.sess.target.pointer_width != 64
        || !matches!(
            abi.conv,
            CanonAbi::Rust | CanonAbi::RustCold | CanonAbi::RustPreserveNone | CanonAbi::C | CanonAbi::X86(X86Call::SysV64)
        )
    {
        if adapted_register(&abi.ret) || abi.args.iter().any(adapted_register) {
            tcx.dcx()
                .fatal("wide SIMD by-value ABI requires SysV AMD64");
        }
        return (fixes, alignment, plan);
    }
    if tcx.sess.target.is_like_darwin && (adapted_register(&abi.ret) || abi.args.iter().any(adapted_register)) {
        tcx.dcx().fatal("wide SIMD by-value ABI requires SysV AMD64");
    }
    if x87_register(&abi.ret) {
        plan.result = 10;
    } else if adapted_register(&abi.ret) {
        plan.result = abi.ret.layout.size.bytes();
    }
    if plan.result == 0 && !abi.args.iter().any(|arg| arg.layout.size.bytes() >= 16) {
        return (fixes, alignment, plan);
    }
    if plan.result != 0 || abi.args.iter().any(adapted_register) {
        for arg in abi.args.iter().chain([&abi.ret]) {
            if adapted_register(arg)
                && !x87_register(arg)
                && !matches!(arg.layout.size.bytes(), 32 | 64)
            {
                tcx.dcx()
                    .fatal("unsupported SIMD argument width for SysV AMD64");
            }
        }
    }
    let mut gp = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
    let mut index = gp;
    let mut fp = 0;
    let mut stack = 0u64;
    for (position, arg) in abi.args.iter().enumerate() {
        for param in arg.get_abi_param(tcx) {
            let ty = param.value_type;
            if let ArgumentPurpose::StructArgument(size) = param.purpose {
                let align = arg.layout.align.bytes();
                alignment = alignment.max(align);
                let aligned = stack.next_multiple_of(align);
                if aligned != stack {
                    fixes.push((index, RustleStackFix::Pad((aligned - stack) as u32)));
                    stack = aligned;
                }
                stack += u64::from(size);
            } else if ty.is_vector() && ty.bytes() > 16 {
                if !adapted_register(arg) {
                    tcx.dcx().fatal("unsupported wide SIMD aggregate");
                }
                let bytes = arg.layout.size.bytes();
                // A variadic argument wider than 128 bits is always passed
                // on the stack. Fixed arguments still consume vector regs.
                let variadic = abi.c_variadic && position >= abi.fixed_count as usize;
                if fp < 8 && !variadic {
                    fixes.push((index, RustleStackFix::Wide));
                    plan.registers.push((fp, bytes));
                    fp += 1;
                } else {
                    alignment = alignment.max(bytes);
                    let aligned = stack.next_multiple_of(bytes);
                    if aligned != stack {
                        fixes.push((index, RustleStackFix::Pad((aligned - stack) as u32)));
                    }
                    fixes.push((index, RustleStackFix::WideStack(bytes as u32)));
                    stack = aligned + bytes;
                }
            } else if ty == types::I128 {
                if gp <= 4 {
                    gp += 2;
                } else {
                    // Tail splits i128 into independent words, whereas
                    // SystemV keeps both halves together and aligned. Make
                    // this explicit even after all GPRs are occupied.
                    if stack % 16 != 0 {
                        fixes.push((index, RustleStackFix::Pad(8)));
                    }
                    fixes.push((index, RustleStackFix::MemoryI128));
                    stack = stack.next_multiple_of(16) + 16;
                }
            } else if ty.is_int() {
                if gp == 6 {
                    stack += 8;
                } else {
                    gp += 1;
                }
            } else if fp == 8 {
                let size = u64::from(ty.bytes().max(8));
                stack = stack.next_multiple_of(size) + size;
            } else {
                fp += 1;
            }
            index += 1;
        }
    }
    plan.stack = stack;
    (fixes, alignment, plan)
}

fn rustle_stack_signature<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    params: &mut Vec<AbiParam>,
) {
    for (index, fix) in rustle_stack_fixes(tcx, abi).0.into_iter().rev() {
        let stack = |n| AbiParam::special(types::I64, ArgumentPurpose::StructArgument(n));
        match fix {
            RustleStackFix::FloatBits(ty) => {
                params[index] = AbiParam::new(ty.as_int());
            }
            RustleStackFix::ZShort => params[index] = AbiParam::new(types::F64),
            RustleStackFix::ZMoveFp(from) => {
                let value = params.remove(from);
                params.insert(index, value);
            }
            RustleStackFix::SkipWord => params.insert(index, AbiParam::new(types::I64)),
            RustleStackFix::StackWord(types::F16 | types::F32) => params[index] = AbiParam::new(types::F64),
            RustleStackFix::StackWord(_) => params[index] = AbiParam::new(types::I64),
            RustleStackFix::SkipV => params.insert(index, AbiParam::new(types::F64)),
            RustleStackFix::PackFields(count, _) => {
                params[index] = AbiParam::new(types::F64);
                params.drain(index + 1..index + count);
            }
            RustleStackFix::DarwinHalf { .. } => params[index] = AbiParam::new(types::I64),
            RustleStackFix::DarwinWideMember => {
                params[index] = AbiParam::new(types::I64);
                params.insert(index + 1, AbiParam::new(types::I64));
            }
            RustleStackFix::PackF32 => {
                params[index] = AbiParam::new(types::F64);
                params.remove(index + 1);
            }
            RustleStackFix::Pad(n) => params.insert(index, stack(n)),
            RustleStackFix::WideStack(n) => params[index] = stack(n),
            RustleStackFix::Wide => params[index] = AbiParam::new(types::F64),
            RustleStackFix::MemoryI128 => params[index] = stack(16),
        }
    }
    if adapted_register(&abi.ret) {
        params.push(AbiParam::special(
            types::I64,
            ArgumentPurpose::StructArgument(8),
        ));
    }
}

fn rustle_stack_args<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    args: &mut Vec<Value>,
) -> (u64, WideAbi) {
    let (fixes, alignment, plan) = rustle_stack_fixes(fx.tcx, abi);
    for (index, fix) in fixes.into_iter().rev() {
        match fix {
            RustleStackFix::StackWord(ty @ (types::F16 | types::F32)) => {
                let narrow = if ty == types::F16 { types::I16 } else { types::I32 };
                let bits = codegen_bitcast(fx, narrow, args[index]);
                let word = fx.bcx.ins().uextend(types::I64, bits);
                args[index] = codegen_bitcast(fx, types::F64, word);
            }
            RustleStackFix::StackWord(_) => {
                args[index] = fx.bcx.ins().uextend(types::I64, args[index]);
            }
            RustleStackFix::ZShort => {
                let slot = fx.create_stack_slot(16, 16);
                slot.store(fx, args[index], MemFlagsData::trusted());
                args[index] = slot.load(fx, types::F64, MemFlagsData::trusted());
            }
            RustleStackFix::ZMoveFp(from) => {
                let value = args.remove(from);
                args.insert(index, value);
            }
            RustleStackFix::SkipV => {
                let zero = cranelift_codegen::ir::immediates::Ieee64::with_bits(0);
                args.insert(index, fx.bcx.ins().f64const(zero));
            }
            RustleStackFix::PackFields(count, ty) => {
                let slot = fx.create_stack_slot(8, 8);
                let zero = fx.bcx.ins().iconst(types::I64, 0);
                slot.store(fx, zero, MemFlagsData::trusted());
                for (i, value) in args.drain(index..index + count).enumerate() {
                    let field = slot.offset_i64(fx, i as i64 * i64::from(ty.bytes()));
                    field.store(fx, value, MemFlagsData::trusted());
                }
                args.insert(index, slot.load(fx, types::F64, MemFlagsData::trusted()));
            }
            RustleStackFix::DarwinHalf { bfloat } => {
                args[index] = aarch64_darwin_promote_half(fx, args[index], bfloat);
            }
            RustleStackFix::DarwinWideMember => {
                let bits = codegen_bitcast(fx, types::I128, args[index]);
                let (lo, hi) = fx.bcx.ins().isplit(bits);
                args[index] = lo;
                args.insert(index + 1, hi);
            }
            RustleStackFix::PackF32 => {
                let lo = codegen_bitcast(fx, types::I32, args[index]);
                let hi = codegen_bitcast(fx, types::I32, args.remove(index + 1));
                let lo = fx.bcx.ins().uextend(types::I64, lo);
                let hi = fx.bcx.ins().uextend(types::I64, hi);
                let shift = fx.bcx.ins().iconst(types::I32, 32);
                let high = fx.bcx.ins().ishl(hi, shift);
                let bits = fx.bcx.ins().bor(lo, high);
                args[index] = codegen_bitcast(fx, types::F64, bits);
            }
            RustleStackFix::FloatBits(ty) => {
                let bits = ty.as_int();
                args[index] = codegen_bitcast(fx, bits, args[index]);
            }
            RustleStackFix::SkipWord => {
                let zero = fx.bcx.ins().iconst(types::I64, 0);
                args.insert(index, zero);
            }
            RustleStackFix::Pad(n) => {
                let slot = fx.create_stack_slot(n, 8);
                let addr = slot.get_addr(fx);
                if n == 8 {
                    let zero = fx.bcx.ins().iconst(types::I64, 0);
                    slot.store(fx, zero, MemFlagsData::trusted());
                } else {
                    let zero = fx.bcx.ins().iconst(types::I8, 0);
                    let size = fx.bcx.ins().iconst(types::I64, i64::from(n));
                    fx.bcx.call_memset(fx.target_config, addr, zero, size);
                }
                args.insert(index, addr);
            }
            RustleStackFix::WideStack(_) => {}
            RustleStackFix::Wide => args[index] = codegen_bitcast(fx, types::F64, args[index]),
            RustleStackFix::MemoryI128 => {
                let slot = fx.create_stack_slot(16, 16);
                slot.store(fx, args[index], MemFlagsData::trusted());
                args[index] = slot.get_addr(fx);
            }
        }
    }
    (alignment, plan)
}

// Cranelift aligns the call frame to 16 bytes. For larger SysV stack
// alignments, copy just the outgoing stack arguments to an aligned frame.
// R10/R11/RAX are scratch. Keep all six integer and eight SSE arguments
// intact and use RBP as the canonical frame base across a possible unwind.
fn rustle_stack_transfer(
    name: &str,
    operand: &str,
    xmm: usize,
    stack: u64,
    align: u64,
    plan: &WideAbi,
    cfi: bool,
) -> String {
    let args = plan.load_arguments();
    if align <= 16 && plan.result == 0 {
        return format!("{args}movl ${xmm}, %eax\njmp *{operand}");
    }
    let outgoing = if plan.result == 0 { stack } else { stack - 8 };
    let frame = rustle_frame(name, outgoing, align, outgoing, cfi);
    let restore = rustle_restore_cfa(cfi);
    let result = if plan.result == 0 {
        String::new()
    } else {
        format!(
            "movq {}(%rbp), %rax\n{}",
            outgoing + 16,
            wide_store(plan.result, 0, "(%rax)")
        )
    };
    format!(
        "movq {operand}, %r11
         {frame}
         {args}
         movl ${xmm}, %eax
         call *%r11
         {result}
         leave
         {restore}
         ret"
    )
}

fn rustle_cfi_bounds(cfi: bool) -> (&'static str, &'static str) {
    if cfi { (".cfi_startproc", ".cfi_endproc") } else { ("", "") }
}

fn rustle_restore_cfa(cfi: bool) -> &'static str {
    if cfi { ".cfi_def_cfa %rsp, 8\n.cfi_restore %rbp" } else { "" }
}

fn rustle_frame(name: &str, stack: u64, align: u64, size: u64, cfi: bool) -> String {
    assert!(stack % 8 == 0 && size >= stack);
    let mut frame = String::from(if cfi {
        "pushq %rbp
         .cfi_def_cfa_offset 16
         .cfi_offset %rbp, -16
         movq %rsp, %rbp
         .cfi_def_cfa_register %rbp"
    } else {
        "pushq %rbp\n         movq %rsp, %rbp"
    });
    if size == 0 {
        return frame;
    }
    frame += &format!(
        "
         leaq -{size}(%rsp), %r10
         andq ${minus_align}, %r10
         .L{name}_probe:
         leaq -4096(%rsp), %rax
         cmpq %r10, %rax
         jbe .L{name}_aligned
         movq %rax, %rsp
         movb $0, (%rsp)
         jmp .L{name}_probe
         .L{name}_aligned:
         movq %r10, %rsp
         movb $0, (%rsp)",
        minus_align = -(align as i64)
    );
    if stack != 0 {
        frame += &format!(
            "
         movq ${stack}, %r10
         .L{name}_copy:
         subq $8, %r10
         movq 16(%rbp,%r10), %rax
         movq %rax, (%rsp,%r10)
         jnz .L{name}_copy"
        );
    }
    frame
}


pub(crate) fn rustle_be8_hfa(params: &[AbiParam]) -> bool {
    aarch64_hfa_params(params) || ((1..=4).contains(&params.len())
        && params.iter().all(|p| p.value_type == types::F16))
}

fn aarch64_hfa_params(params: &[AbiParam]) -> bool {
    (1..=4).contains(&params.len())
        && matches!(params[0].value_type, types::F32 | types::F64)
        && params.iter().all(|p| p.value_type == params[0].value_type)
}

fn aarch64_half_hfa<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
    params: &[AbiParam],
    fixed: bool,
) -> bool {
    let half = (1..=4).contains(&params.len())
        && params.iter().all(|p| p.value_type == types::F16)
        && arg.layout.size.bytes() == (2 * params.len()) as u64
        && crate::rustle_aarch64_fp_abi(tcx.sess);
    if !half || fixed {
        return half;
    }
    // A half register can also carry bfloat16. Check every leaf of
    // nested records instead of inferring binary16 from the ABI class.
    if !aarch64_elf_varargs(tcx) && !tcx.sess.target.is_like_darwin {
        return false;
    }
    let cx = FullyMonomorphizedLayoutCx(tcx);
    let fields = arg.layout.fields.count();
    if (fields == params.len()
        && (0..fields).all(|i| arg.layout.field(&cx, i).ty == tcx.types.f16))
        || (fields == 1 && matches!(arg.layout.field(&cx, 0).ty.kind(),
            ty::Array(elem, _) if *elem == tcx.types.f16))
    {
        return true;
    }
    // At most four members. Reject padding, zero-sized fields and
    // unions, and avoid recursion through chains of transparent types.
    let mut pending = vec![arg.layout];
    let mut leaves = 0;
    while let Some(layout) = pending.pop() {
        if layout.ty == tcx.types.f16 {
            leaves += 1;
            continue;
        }
        match layout.ty.kind() {
            ty::Array(..) => {}
            ty::Adt(def, _) if def.is_struct() && (def.repr().c() || def.repr().transparent()) => {}
            _ => return false,
        }
        let fields = layout.fields.count();
        if !(1..=4).contains(&fields) || leaves + pending.len() + fields > params.len() {
            return false;
        }
        pending.extend((0..fields).map(|i| layout.field(&cx, i)));
    }
    leaves == params.len()
}

// Quad members occupy full 16-byte slots. They need the same
// all-or-nothing register allocation as other HFAs, without repacking.
fn aarch64_quad_hfa<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
    params: &[AbiParam],
    fixed: bool,
) -> bool {
    (1..=4).contains(&params.len())
        && params.iter().all(|p| p.value_type == types::F128)
        && (fixed || arg.layout.align.bytes() >= 16)
        && arg.layout.size.bytes() == (16 * params.len()) as u64
        && crate::rustle_aarch64_fp_abi(tcx.sess)
}

// Cast mode carries each homogeneous vector member as 8 or 16 bytes.
// One member needs no filler, but still affects a following va_list.
// Packing does not change the member class. For unnamed 128-bit
// records, GNU va_arg uses a different stack boundary if packed.
// Keep them unsupported as for packed quad records.
fn aarch64_hva<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
    params: &[AbiParam],
    fixed: bool,
) -> bool {
    (1..=4).contains(&params.len())
        && params[0].value_type.is_vector() && matches!(params[0].value_type.bytes(), 8 | 16)
        && params.iter().all(|p| p.value_type == params[0].value_type)
        && (fixed || params[0].value_type.bytes() == 8 || arg.layout.align.bytes() >= 16)
        && arg.layout.size.bytes() == u64::from(params[0].value_type.bytes()) * params.len() as u64
        && crate::rustle_aarch64_fp_abi(tcx.sess)
}

// Explicit record alignment does not widen the members. Unpadded
// floating-point records still use consecutive SIMD registers or
// spill as a unit with the natural alignment of their fields.
fn aarch64_aligned_record<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
    params: &[AbiParam],
) -> bool {
    arg.layout.align.bytes() >= 16 && matches!(params.len(), 2 | 4)
        && matches!(params[0].value_type.bytes(), 4 | 8)
        && arg.layout.size.bytes() == u64::from(params[0].value_type.bytes()) * params.len() as u64
        && crate::rustle_aarch64_fp_abi(tcx.sess)
}

// These ELF targets use the ordinary AAPCS64 bank for direct short
// vectors, HVAs and homogeneous half and quad records in the unnamed suffix.
fn aarch64_elf_varargs(tcx: TyCtxt<'_>) -> bool {
    crate::rustle_elf_aapcs64(&tcx.sess.target) && crate::rustle_aarch64_fp_abi(tcx.sess)
}

// A scalar Darwin half is promoted to double. For bfloat16 the
// binary32 representation is its payload in the high half-word.
fn aarch64_darwin_promote_half(fx: &mut FunctionCx<'_, '_, '_>, value: Value, bfloat: bool) -> Value {
    let input = if bfloat {
        let bits = codegen_bitcast(fx, types::I16, value);
        let bits = fx.bcx.ins().uextend(types::I32, bits);
        let shift = fx.bcx.ins().iconst(types::I32, 16);
        let bits = fx.bcx.ins().ishl(bits, shift);
        codegen_bitcast(fx, types::F32, bits)
    } else {
        value
    };
    let double = fx.bcx.ins().fpromote(types::F64, input);
    codegen_bitcast(fx, types::I64, double)
}

// Unnamed Darwin records occupy consecutive words, regardless of
// record alignment. As with named records, check the total size and
// homogeneous type without applying ELF va_arg packing restrictions.
fn aarch64_darwin_record<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
    params: &[AbiParam],
) -> bool {
    matches!(arg.mode, PassMode::Cast { .. })
        && (aarch64_quad_hfa(tcx, arg, params, true) || aarch64_hva(tcx, arg, params, true))
}

fn aarch64_hfa_fixes<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    fixes: &mut Vec<(usize, RustleStackFix)>,
) {
    let mut index = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
    let mut fp = 0;
    for (ordinal, arg) in abi.args.iter().enumerate() {
        let params = arg.get_abi_param(tcx);
        let n = params.len();
        // Darwin packs scalar stack arguments, but an integer aggregate
        // classified in i64 units still consumes a full final word.
        if tcx.sess.target.is_like_darwin
            && let PassMode::Cast { cast, .. } = &arg.mode
            && cast.prefix.is_empty() && cast.rest.unit.size.bytes() == 8
            && let Some(last) = params.last()
            && last.value_type.is_int() && last.value_type.bytes() < 8
        {
            fixes.push((index + n - 1, RustleStackFix::StackWord(last.value_type)));
        }
        let fixed = !abi.c_variadic || ordinal < abi.fixed_count as usize;
        let half = aarch64_half_hfa(tcx, arg, &params, fixed);
        let wide = (aarch64_hva(tcx, arg, &params, fixed)
            || aarch64_quad_hfa(tcx, arg, &params, fixed))
            && (fixed || aarch64_elf_varargs(tcx));
        let hfa = matches!(arg.mode, PassMode::Cast { .. })
            && (half || wide || aarch64_hfa_params(&params));
        // Apple passes all unnamed fields on the stack via integer
        // carriers. Keep adjacent singles in one word even when v0..v7
        // are still free. No FP register fillers are needed here.
        let apple_unnamed = tcx.sess.target.is_like_darwin && abi.c_variadic
            && ordinal >= abi.fixed_count as usize;
        if apple_unnamed && matches!(arg.mode, PassMode::Direct(_))
            && let BackendRepr::Scalar(scalar) = arg.layout.backend_repr
            && let rustc_abi::Primitive::Float(kind) = scalar.primitive()
            && matches!(kind, rustc_abi::Float::F16 | rustc_abi::Float::F16B)
        {
            fixes.push((index, RustleStackFix::DarwinHalf { bfloat: kind == rustc_abi::Float::F16B }));
        }
        // Darwin aligns an unnamed quad or 128-bit vector to 16 bytes,
        // but a homogeneous record of these starts at the next 8-byte
        // stack word. Two integer slots per member preserve that offset.
        if apple_unnamed && aarch64_darwin_record(tcx, arg, &params)
            && params[0].value_type.bytes() == 16
        {
            for i in 0..n {
                fixes.push((index + i, RustleStackFix::DarwinWideMember));
            }
        }
        let spill = hfa && fp + n > 8;
        if spill && !apple_unnamed {
            // Stage C: exhaust the SIMD argument bank before the first
            // member when the entire HFA cannot fit in v0..v7.
            for _ in fp..8 {
                fixes.push((index, RustleStackFix::SkipV));
            }
            fp = 8;
        } else {
            fp += params.iter().filter(|p| p.value_type.is_float() || p.value_type.is_vector()).count();
            fp = fp.min(8);
        }
        // Darwin packs adjacent named halves, but an unnamed half
        // record occupies a single eight-byte stack slot regardless
        // of the number of available SIMD registers.
        if half && ((apple_unnamed && matches!(arg.mode, PassMode::Cast { .. }))
            || (spill && n > 1 && !tcx.sess.target.is_like_darwin))
        {
            fixes.push((index, RustleStackFix::PackFields(n, types::F16)));
        }
        // Non-Apple CLIF rounds each scalar spill up to 8 bytes.
        if hfa && params[0].value_type == types::F32
            && (apple_unnamed || (spill && !tcx.sess.target.is_like_darwin))
        {
            for pair in 0..n / 2 {
                fixes.push((index + 2 * pair, RustleStackFix::PackF32));
            }
        }
        index += n;
    }
}

// LP64D passes fixed half/single/double floats in integer slots after
// fa0..fa7. The back end also splits I128 and F128 into two I64s before allocating
// stack slots, so explicitly preserve the original 16-byte alignment.
fn riscv64_stack_fixes<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    fixes: &mut Vec<(usize, RustleStackFix)>,
) {
    let mut index = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
    let mut words = index;
    // LP64 has no floating-point argument bank, even on CPUs with F/D.
    let mut fp = if crate::rustle_softfloat(tcx.sess) { 8 } else { 0 };
    for (ordinal, arg) in abi.args.iter().enumerate() {
        let unnamed = abi.c_variadic && ordinal >= abi.fixed_count as usize;
        for param in arg.get_abi_param(tcx) {
            let ty = param.value_type;
            if matches!(ty, types::F16 | types::F32 | types::F64) && !unnamed && fp < 8 {
                fp += 1;
            } else {
                if matches!(ty, types::F16 | types::F32 | types::F64) {
                    fixes.push((index, RustleStackFix::FloatBits(ty)));
                }
                if matches!(ty, types::I128 | types::F128) {
                    // Fixed parameters may straddle a7 and the first stack
                    // word. Unnamed aligned pairs always start at an even word.
                    if (unnamed || words >= 8) && words % 2 != 0 {
                        fixes.push((index, RustleStackFix::SkipWord));
                        words += 1;
                    }
                    words += 2;
                } else {
                    words += 1;
                }
            }
            index += 1;
        }
    }
}
