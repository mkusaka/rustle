// Rustc classifies aggregates, but CLIF StructArgument records only a byte
// count. Restore 16-byte alignment on the SysV stack. Also avoid consuming
// R9 for an i128 which cannot fit in the last remaining integer register.
#[derive(Clone, Copy)]
enum RustleStackFix {
    Pad,
    MemoryI128,
}

fn rustle_stack_fixes<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
) -> Vec<(usize, RustleStackFix)> {
    let mut fixes = Vec::new();
    if tcx.sess.target.arch != Arch::X86_64
        || tcx.sess.target.os != rustc_target::spec::Os::Linux
        || tcx.sess.target.pointer_width != 64
        || !matches!(abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::SysV64))
        || !abi.args.iter().any(|arg| arg.layout.size.bytes() >= 16)
    {
        return fixes;
    }
    let mut gp = usize::from(matches!(abi.ret.mode, PassMode::Indirect { .. }));
    let mut index = gp;
    let mut fp = 0;
    let mut stack = 0u64;
    for arg in abi.args.iter() {
        for param in arg.get_abi_param(tcx) {
            let ty = param.value_type;
            if let ArgumentPurpose::StructArgument(size) = param.purpose {
                if arg.layout.align.bytes() == 16 && stack % 16 != 0 {
                    fixes.push((index, RustleStackFix::Pad));
                    stack += 8;
                }
                stack += u64::from(size);
            } else if ty == types::I128 {
                if gp <= 4 {
                    gp += 2;
                } else {
                    if gp == 5 {
                        if stack % 16 != 0 {
                            fixes.push((index, RustleStackFix::Pad));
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
    fixes
}

fn rustle_stack_signature<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    params: &mut Vec<AbiParam>,
) {
    for (index, fix) in rustle_stack_fixes(tcx, abi).into_iter().rev() {
        let stack = |n| AbiParam::special(types::I64, ArgumentPurpose::StructArgument(n));
        match fix {
            RustleStackFix::Pad => params.insert(index, stack(8)),
            RustleStackFix::MemoryI128 => params[index] = stack(16),
        }
    }
}

fn rustle_stack_args<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    args: &mut Vec<Value>,
) {
    for (index, fix) in rustle_stack_fixes(fx.tcx, abi).into_iter().rev() {
        let slot = fx.create_stack_slot(16, 16);
        match fix {
            RustleStackFix::Pad => {
                let zero = fx.bcx.ins().iconst(types::I64, 0);
                slot.store(fx, zero, MemFlagsData::trusted());
                args.insert(index, slot.get_addr(fx));
            }
            RustleStackFix::MemoryI128 => {
                slot.store(fx, args[index], MemFlagsData::trusted());
                args[index] = slot.get_addr(fx);
            }
        }
    }
}
