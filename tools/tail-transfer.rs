// The x64 Tail and SystemV conventions share the same argument registers.
// Only accept layouts where they use the same amount of stack as well.
// An i128 that cannot fit in registers is split differently by Tail.
fn rustle_tail_stack(sig: &Signature) -> Option<u32> {
    let (mut gp, mut fp, mut stack) = (0, 0, 0u32);
    for param in &sig.params {
        if let ArgumentPurpose::StructArgument(bytes) = param.purpose {
            stack += bytes;
            continue;
        }
        if !matches!(
            param.purpose,
            ArgumentPurpose::Normal | ArgumentPurpose::StructReturn
        ) {
            return None;
        }
        let ty = param.value_type;
        if ty == types::I128 {
            if gp > 4 {
                return None;
            }
            gp += 2;
        } else if ty.is_int() {
            gp += 1;
            if gp > 6 {
                stack += 8;
            }
        } else {
            fp += 1;
            if fp > 8 {
                let size = ty.bytes().max(8);
                stack = stack.next_multiple_of(size) + size;
            }
        }
    }
    Some(stack.next_multiple_of(16))
}

// CLIF Tail normally pops incoming stack arguments and returns a second
// integer in RCX. SysV requires caller cleanup, then RDX and RCX for
// the second and third integer results. Route ordinary
// returns through a leaf that receives the result as arguments, with the
// original stack footprint. No new return address is pushed. Run this
// after codegen so a return block can precede the first become in MIR.
pub(crate) fn rustle_tail_exits(fx: &mut FunctionCx<'_, '_, '_>) {
    use cranelift_codegen::cursor::{Cursor, FuncCursor};
    use std::hash::{DefaultHasher, Hash, Hasher};
    if fx.fn_abi.conv == CanonAbi::RustTail || fx.bcx.func.signature.call_conv != CallConv::Tail {
        return;
    }
    let sig = &fx.bcx.func.signature;
    let bytes = rustle_tail_stack(sig).unwrap();
    let sret = fx.fn_abi.ret.get_abi_return(fx.tcx).0.is_some();
    let mut params = sig.returns.clone();
    if sret {
        params.push(AbiParam::new(types::I64));
    }
    let gp = params
        .iter()
        .filter(|p| p.value_type.is_int())
        .map(|p| if p.value_type == types::I128 { 2 } else { 1 })
        .sum::<usize>();
    if (bytes == 0 && gp <= 1) || fx.bcx.func.layout.entry_block().is_none() {
        return;
    }
    let exits: Vec<_> = fx
        .bcx
        .func
        .layout
        .blocks()
        .filter_map(|block| fx.bcx.func.layout.last_inst(block))
        .filter(|&inst| {
            fx.bcx.func.dfg.insts[inst].opcode() == cranelift_codegen::ir::Opcode::Return
        })
        .collect();
    if exits.is_empty() {
        return;
    }
    if fx.cgu_name == rustc_span::sym::dummy_cgu_name || gp > 3 {
        fx.tcx
            .dcx()
            .span_fatal(fx.mir.span, "unsupported SysV tail return layout");
    }
    let padding = if bytes == 0 {
        0
    } else {
        6 - gp + bytes as usize / 8
    };
    params.extend((0..padding).map(|_| AbiParam::new(types::I64)));
    let helper = Signature {
        params,
        returns: sig.returns.clone(),
        call_conv: CallConv::Tail,
    };
    let mut hash = DefaultHasher::new();
    (&fx.symbol_name, fx.cgu_name.as_str()).hash(&mut hash);
    let name = format!("__rustle_tail_exit_{:016x}", hash.finish());
    let id = fx
        .module
        .declare_function(&name, Linkage::Import, &helper)
        .unwrap();
    let target = fx.module.declare_func_in_func(id, fx.bcx.func);
    // The exit helper never calls out or owns a landing pad. A stack walk
    // may need its frame, even though an exception never passes through it.
    let (start, end) = rustle_cfi_bounds(fx.tcx.sess.must_emit_unwind_tables());
    fx.inline_asm.push_str(&format!(
        "\n.pushsection .text.{name},\"ax\",@progbits\n\
         .globl {name}\n.hidden {name}\n.type {name},@function\n\
         {name}:\n.att_syntax prefix\n{start}\n\
         movq %rdx, %rcx\nmovq %rdi, %rax\nmovq %rsi, %rdx\nret\n{end}\n\
         .size {name}, .-{name}\n.popsection\n"
    ));
    for inst in exits {
        let mut values = fx.bcx.func.dfg.inst_args(inst).to_vec();
        if sret {
            let start = fx.bcx.func.layout.entry_block().unwrap();
            values.push(fx.bcx.func.dfg.block_params(start)[0]);
        }
        let mut cursor = FuncCursor::new(fx.bcx.func).at_inst(inst);
        if padding != 0 {
            let zero = cursor.ins().iconst(types::I64, 0);
            values.extend(std::iter::repeat_n(zero, padding));
        }
        cursor.ins().return_call(target, &values);
        cursor.remove_inst();
    }
}

fn rustle_tail_transfer<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    source_info: mir::SourceInfo,
    fn_abi: &FnAbi<'tcx, Ty<'tcx>>,
    func_ref: CallTarget,
    first_arg_override: Option<Value>,
    args: Vec<CallArgument<'tcx>>,
) {
    use rustc_target::callconv::IndirectMode;
    let mut sig = clif_sig_from_fn_abi(fx.tcx, fx.target_config.default_call_conv, fn_abi);
    let ordinary = fn_abi.conv != CanonAbi::RustTail;
    let mut unused = 0;
    let triple = fx.tcx.sess.opts.target_triple.to_string();
    let sibling = ordinary && (crate::rustle_linux_arm64(&triple)
        || crate::rustle_linux_rv64(&triple)
        || crate::toolchain::rustle_bare_binutils(&triple));
    if sibling {
        // SystemV preserves the caller's incoming argument area. CLIF Tail
        // instead pops it on a normal return and reserves x0/x1 on AArch64.
        if !matches!(sig.call_conv, CallConv::SystemV | CallConv::RustlePreserveNone)
            || sig != fx.bcx.func.signature
            || fn_abi.conv != fx.fn_abi.conv
            || !matches!(
                fn_abi.conv,
                CanonAbi::Rust | CanonAbi::RustCold | CanonAbi::RustPreserveNone | CanonAbi::C
            )
            || fn_abi.c_variadic
            || fx.fn_abi.c_variadic
        {
            fx.tcx
                .dcx()
                .span_fatal(source_info.span, "incompatible sibling tail-call layout");
        }
        fx.bcx.func.rustle_sibling_tail = true;
    } else if ordinary {
        let incoming_space = rustle_tail_stack(&fx.bcx.func.signature);
        let outgoing_space = rustle_tail_stack(&sig);
        let space = incoming_space
            .zip(outgoing_space)
            .and_then(|(caller, callee)| caller.checked_sub(callee));
        let (_, incoming_align, incoming_plan) = rustle_stack_fixes(fx.tcx, fx.fn_abi);
        let (_, outgoing_align, outgoing_plan) = rustle_stack_fixes(fx.tcx, fn_abi);
        if fx.tcx.sess.target.arch != Arch::X86_64
            || sig.call_conv != CallConv::SystemV
            || fn_abi.conv != fx.fn_abi.conv
            || !matches!(
                fn_abi.conv,
                CanonAbi::Rust
                    | CanonAbi::RustCold
                    | CanonAbi::RustPreserveNone
                    | CanonAbi::C
                    | CanonAbi::X86(X86Call::SysV64)
            )
            || fx.tcx.sess.target.os != rustc_target::spec::Os::Linux
            || fx.pointer_type != types::I64
            || space.is_none()
            || sig.returns != fx.bcx.func.signature.returns
            || fn_abi.c_variadic
            || ((incoming_plan.needed() || outgoing_plan.needed())
                && (incoming_plan != outgoing_plan || sig.params != fx.bcx.func.signature.params))
            || outgoing_align > incoming_align
        {
            fx.tcx
                .dcx()
                .span_fatal(source_info.span, "incompatible SysV tail-call layout");
        }
        unused = space.unwrap();
        // Keep the original declarations SystemV. Only this body and
        // its terminal transfer need CLIF's tail-call convention.
        fx.bcx.func.signature.call_conv = CallConv::Tail;
        sig.call_conv = CallConv::Tail;
    }
    let entry = fx.bcx.func.layout.entry_block().unwrap();
    let mut incoming = fx.bcx.func.dfg.block_params(entry).to_vec();
    let incoming_fixes = rustle_stack_fixes(fx.tcx, fx.fn_abi).0;
    for (index, fix) in incoming_fixes {
        if matches!(fix, RustleStackFix::Pad(_) | RustleStackFix::SkipWord) {
            incoming.remove(index);
        }
    }
    let mut values = Vec::new();
    let mut copies = Vec::new();
    let mut vector_slots = Vec::new();
    let sret = fn_abi.ret.get_abi_return(fx.tcx).0.is_some();
    if sret != fx.fn_abi.ret.get_abi_return(fx.tcx).0.is_some() {
        fx.tcx
            .dcx()
            .span_fatal(source_info.span, "incompatible tail-call result slot");
    }
    if sret {
        values.push(incoming[0]);
    }
    for (index, (arg, abi)) in args.into_iter().zip(fn_abi.args.iter()).enumerate() {
        if let (0, Some(data)) = (index, first_arg_override) {
            values.push(data);
            continue;
        }
        if adapted_register(abi) {
            // Never hand the adapter a pointer into the retiring body.
            // Copy each register's new contents into its incoming slot.
            let temp = CPlace::new_stack_slot(fx, abi.layout);
            temp.write_cvalue(fx, arg.value);
            let slot = incoming[values.len()];
            if fx.bcx.func.dfg.value_type(slot) == types::F64 {
                let ptr = codegen_bitcast(fx, types::I64, slot);
                copies.push((CPlace::for_ptr(Pointer::new(ptr), abi.layout), temp));
                values.push(ptr);
            } else {
                values.push(temp.to_ptr().get_addr(fx));
            }
        } else if let PassMode::Indirect {
            mode: IndirectMode::Pointer,
            ..
        } = abi.mode
        {
            // A by-value indirect Rust argument is caller-owned storage
            // transferred to us. Reuse it for a matching parameter. Read
            // every source before writing any slot to allow permutations.
            // extern "tail" permits different signatures. A vector may
            // change its lane type or argument position, but the storage
            // must still be caller-owned by-value storage of the same
            // layout. Never borrow a scalar pointer, reference or sret.
            let vector = !ordinary && abi.layout.ty.is_simd();
            let index = fx
                .fn_abi
                .args
                .iter()
                .enumerate()
                .find_map(|(i, source)| {
                    if !matches!(
                        source.mode,
                        PassMode::Indirect {
                            mode: IndirectMode::Pointer,
                            ..
                        }
                    ) {
                        return None;
                    }
                    if vector {
                        (source.layout.ty.is_simd()
                            && source.layout.size == abi.layout.size
                            && source.layout.align == abi.layout.align
                            && !vector_slots.contains(&i))
                        .then_some(i)
                    } else {
                        (i == index && source.layout.ty == abi.layout.ty).then_some(i)
                    }
                })
                .unwrap_or_else(|| {
                    fx.tcx
                        .dcx()
                        .span_fatal(source_info.span, "incompatible indirect tail argument")
                });
            if vector {
                vector_slots.push(index);
            }
            let offset = usize::from(sret)
                + fx.fn_abi.args[..index]
                    .iter()
                    .map(|param| param.get_abi_param(fx.tcx).len())
                    .sum::<usize>();
            let ptr = incoming[offset];
            let temp = CPlace::new_stack_slot(fx, abi.layout);
            temp.write_cvalue(fx, arg.value);
            copies.push((CPlace::for_ptr(Pointer::new(ptr), abi.layout), temp));
            values.push(ptr);
        } else if matches!(
            abi.mode,
            PassMode::Indirect {
                mode: IndirectMode::OnStack,
                ..
            }
        ) {
            // CLIF copies StructArgument into the incoming stack area
            // during return_call. The outgoing values may refer to that
            // same area, so stage all sources in distinct temporaries.
            values.extend(adjust_arg_for_abi(fx, arg.value, abi, false));
        } else if matches!(
            abi.mode,
            PassMode::Indirect { .. } | PassMode::IndirectUnsized { .. }
        ) {
            fx.tcx
                .dcx()
                .span_fatal(source_info.span, "unsupported indirect tail argument mode");
        } else {
            values.extend(adjust_arg_for_abi(fx, arg.value, abi, arg.is_owned));
        }
    }
    for (slot, temp) in copies {
        let value = temp.to_cvalue(fx);
        slot.write_cvalue(fx, value);
    }
    if ordinary {
        let (_, wide) = rustle_stack_args(fx, fn_abi, &mut values);
        // A virtual receiver becomes a thin pointer during dispatch.
        // Keep any released stack words as trailing, unused arguments,
        // so Tail leaves the caller's stack pointer in the same place.
        if unused != 0 {
            let slot = fx.create_stack_slot(unused, 8);
            let addr = slot.get_addr(fx);
            let zero = fx.bcx.ins().iconst(types::I8, 0);
            let bytes = fx.bcx.ins().iconst(types::I64, i64::from(unused));
            fx.bcx.call_memset(fx.target_config, addr, zero, bytes);
            sig.params.push(AbiParam::special(
                types::I64,
                ArgumentPurpose::StructArgument(unused),
            ));
            values.push(addr);
        }
        let addr = match func_ref {
            CallTarget::Direct(f) => fx.bcx.ins().func_addr(fx.pointer_type, f),
            CallTarget::Indirect(_, f) => f,
        };
        if wide.needed() {
            let helper = rustle_wide_tail(fx, &sig, &wide, &mut values, addr);
            fx.bcx.ins().return_call(helper, &values);
        } else {
            let target = fx.bcx.import_signature(sig);
            fx.bcx.ins().return_call_indirect(target, addr, &values);
        }
    } else {
        match func_ref {
            CallTarget::Direct(f) => fx.bcx.ins().return_call(f, &values),
            CallTarget::Indirect(sig, f) => fx.bcx.ins().return_call_indirect(sig, f, &values),
        };
    }
}

// A wide-vector entry calls the CLIF body from a private frame. A tail
// transfer must discard that frame too. CLIF's return_call first restores
// the entry's RBP and puts outgoing stack arguments at RSP+8. The leaf
// below copies them back to the original caller and jumps to the external
// ABI symbol. Its CFA describes the entry frame until the final leave.
fn rustle_wide_tail(
    fx: &mut FunctionCx<'_, '_, '_>,
    sig: &Signature,
    plan: &WideAbi,
    values: &mut Vec<Value>,
    target: Value,
) -> FuncRef {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut hash = DefaultHasher::new();
    (&fx.symbol_name, fx.cgu_name.as_str(), fx.inline_asm_index).hash(&mut hash);
    fx.inline_asm_index += 1;
    let name = format!("__rustle_wide_tail_{:016x}", hash.finish());
    // The jump retires the entry frame before the destination executes.
    // Describe that frame from the first byte (including an IBT marker).
    let cfi = fx.tcx.sess.must_emit_unwind_tables();
    let (start, end) = if cfi {
        (".cfi_startproc\n.cfi_def_cfa %rbp,16\n.cfi_offset %rbp,-16", ".cfi_endproc")
    } else {
        ("", "")
    };
    let restore = rustle_restore_cfa(cfi);
    let mut code = String::new();
    if plan.result != 0 {
        // No result is written in this frame. Reuse the private result
        // pointer slot for the destination address.
        let slot = fx.create_stack_slot(8, 8);
        slot.store(fx, target, MemFlagsData::trusted());
        values.push(slot.get_addr(fx));
        code += &format!("movq {}(%rsp), %r11\n", plan.stack + 8);
    } else {
        // The first register's spill address is fixed by wide_entry, so
        // its XMM pointer carrier is free for the destination instead.
        let (reg, _) = plan.registers[0];
        let (slot, _) = sig
            .params
            .iter()
            .enumerate()
            .filter(|(_, p)| p.value_type.is_float() || p.value_type.is_vector())
            .nth(reg)
            .unwrap();
        values[slot] = codegen_bitcast(fx, types::F64, target);
        code += &format!("movq %xmm{reg}, %r11\n");
    }
    let mut offset = plan.stack + if plan.result == 0 { 0 } else { 8 };
    for &(reg, width) in &plan.registers {
        offset = offset.next_multiple_of(width);
        code += &format!(
            "vmovdqu{}\n",
            wide_load(width, reg, &format!("{}(%rsp)", offset + 8))
        );
        offset += width;
    }
    if plan.stack != 0 {
        code += &format!(
            "movq ${}, %r10
             .L{name}_copy:
             subq $8, %r10
             movq 8(%rsp,%r10), %rax
             movq %rax, 16(%rbp,%r10)
             jnz .L{name}_copy\n",
            plan.stack
        );
    }
    // A wide return_call bypasses the public wrapper's epilogue. Put
    // the tail event here, after the arguments are ready but before LEAVE.
    // The assembler sees the wrapper first, including for filtered entries.
    // Without its exit label (e.g. threshold, skip-exit or instrument_fn=off),
    // neither the helper sled nor its map record may be emitted.
    if fx
        .tcx
        .sess
        .opts
        .unstable_opts
        .instrument_xray
        .as_ref()
        .is_some_and(|x| !x.never && !x.skip_exit)
    {
        let body = wide_body(fx.tcx, fx.instance).unwrap_or_else(|| {
            fx.tcx
                .dcx()
                .fatal("XRay wide tail transfer requires a public SysV adapter")
        });
        code += &format!(
            ".ifdef .L{body}_xray_exit\n\
             .balign 2,0x90\n.L{name}_tail:\n.byte 0xeb,9\n.fill 9,1,0x90\n\
             .pushsection xray_instr_map,\"ao\",@progbits,.L{name}_tail\n\
             .balign 8\n.quad .L{name}_tail-.\n.quad .L{body}_xray-.\n\
             .byte 2,1,2\n.zero 13\n.popsection\n.endif\n"
        );
    }
    fx.inline_asm.push_str(&format!(
        "\n.pushsection .text.{name},\"ax\",@progbits\n\
         .globl {name}\n.hidden {name}\n.type {name},@function\n\
         {name}:\n.att_syntax prefix\n{start}\n\
         {code}\n\
         leave\n{restore}\njmp *%r11\n{end}\n\
         .size {name}, .-{name}\n.popsection\n"
    ));
    let id = fx
        .module
        .declare_function(&name, Linkage::Import, sig)
        .unwrap();
    fx.module.declare_func_in_func(id, fx.bcx.func)
}
