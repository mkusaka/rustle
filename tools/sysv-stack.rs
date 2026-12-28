// Rustc classifies aggregates, but CLIF StructArgument records only a byte
// count. Restore aggregate alignment on the SysV stack. Also avoid consuming
// R9 for an i128 which cannot fit in the last remaining integer register.
#[derive(Clone, Copy)]
enum RustleStackFix {
    Pad(u32),
    MemoryI128,
}

fn rustle_stack_fixes<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
) -> (Vec<(usize, RustleStackFix)>, u64) {
    let mut alignment = 16;
    let mut fixes = Vec::new();
    if tcx.sess.target.arch != Arch::X86_64
        || tcx.sess.target.os != rustc_target::spec::Os::Linux
        || tcx.sess.target.pointer_width != 64
        || !matches!(abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::SysV64))
        || !abi.args.iter().any(|arg| arg.layout.size.bytes() >= 16)
    {
        return (fixes, alignment);
    }
    let mut gp = usize::from(matches!(abi.ret.mode, PassMode::Indirect { .. }));
    let mut index = gp;
    let mut fp = 0;
    let mut stack = 0u64;
    for arg in abi.args.iter() {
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
            } else if ty == types::I128 {
                if gp <= 4 {
                    gp += 2;
                } else {
                    if gp == 5 {
                        if stack % 16 != 0 {
                            fixes.push((index, RustleStackFix::Pad(8)));
                        }
                        fixes.push((index, RustleStackFix::MemoryI128));
                    }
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
    (fixes, alignment)
}

fn rustle_stack_signature<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    params: &mut Vec<AbiParam>,
) {
    for (index, fix) in rustle_stack_fixes(tcx, abi).0.into_iter().rev() {
        let stack = |n| AbiParam::special(types::I64, ArgumentPurpose::StructArgument(n));
        match fix {
            RustleStackFix::Pad(n) => params.insert(index, stack(n)),
            RustleStackFix::MemoryI128 => params[index] = stack(16),
        }
    }
}

fn rustle_stack_args<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    args: &mut Vec<Value>,
) -> u64 {
    let (fixes, alignment) = rustle_stack_fixes(fx.tcx, abi);
    for (index, fix) in fixes.into_iter().rev() {
        match fix {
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
            RustleStackFix::MemoryI128 => {
                let slot = fx.create_stack_slot(16, 16);
                slot.store(fx, args[index], MemFlagsData::trusted());
                args[index] = slot.get_addr(fx);
            }
        }
    }
    alignment
}

// Cranelift aligns the call frame to 16 bytes. For larger SysV stack
// alignments, copy just the outgoing stack arguments to an aligned frame.
// R10/R11/RAX are scratch. Keep all six integer and eight SSE arguments
// intact and use RBP as the canonical frame base across a possible unwind.
fn rustle_stack_transfer(name: &str, operand: &str, xmm: usize, stack: u64, align: u64) -> String {
    if align <= 16 {
        return format!("movl ${xmm}, %eax\njmp *{operand}");
    }
    assert!(stack != 0 && stack % 8 == 0);
    format!(
        ".cfi_startproc
         movq {operand}, %r11
         pushq %rbp
         .cfi_def_cfa_offset 16
         .cfi_offset %rbp, -16
         movq %rsp, %rbp
         .cfi_def_cfa_register %rbp
         leaq -{stack}(%rsp), %r10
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
         movb $0, (%rsp)
         movq ${stack}, %r10
         .L{name}_copy:
         subq $8, %r10
         movq 16(%rbp,%r10), %rax
         movq %rax, (%rsp,%r10)
         jnz .L{name}_copy
         movl ${xmm}, %eax
         call *%r11
         leave
         .cfi_def_cfa %rsp, 8
         .cfi_restore %rbp
         ret
         .cfi_endproc",
        minus_align = -(align as i64)
    )
}
