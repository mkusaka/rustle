// On x86-64 Linux, vectorcall uses positional RCX/RDX/R8/R9 and XMM0..5,
// SysV call clobbers and no Windows shadow space. Use unused SysV register
// parameters to select the registers directly. Both ends share this map.
struct VectorCall {
    signature: Vec<AbiParam>,
    // The original positional parameter and the corresponding SysV index.
    positions: Vec<(usize, VectorArg)>,
    plan: WideAbi,
}

enum VectorArg {
    Direct,
    Spill(Type),
    WideRegister,
    WideSpill(u32),
}

fn vectorcall<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> Option<VectorCall> {
    if abi.conv != CanonAbi::X86(X86Call::Vectorcall) {
        return None;
    }
    if tcx.sess.target.arch != Arch::X86_64
        || tcx.sess.target.os != rustc_target::spec::Os::Linux
        || tcx.sess.target.pointer_width != 64
    {
        tcx.dcx().fatal("vectorcall requires x86-64 Linux");
    }
    let (sret, _) = abi.ret.get_abi_return(tcx);
    let params = sret
        .into_iter()
        .chain(abi.args.iter().flat_map(|arg| arg.get_abi_param(tcx)));
    // Six GPRs and eight XMM registers. Additional parameters are always
    // stack slots. Positions 4 and 5 have stack slots even when in XMM.
    let mut signature = vec![AbiParam::new(types::I64); 6];
    signature.extend([AbiParam::new(types::F64); 8]);
    let mut positions = Vec::new();
    let mut plan = WideAbi::default();
    for (i, param) in params.enumerate() {
        let ty = param.value_type;
        if (ty.bytes() > 16 && !(ty.is_vector() && matches!(ty.bytes(), 32 | 64)))
            || ty == types::I128
            || ty == types::F128
        {
            tcx.dcx().fatal("unsupported vectorcall parameter width");
        }
        if i >= 4 {
            plan.stack += 8;
            signature.push(AbiParam::new(types::I64));
        }
        let fp = ty.is_float() || ty.is_vector();
        let index = if fp && i < 6 {
            6 + i
        } else if i < 4 {
            [3, 2, 4, 5][i]
        } else {
            14 + i - 4
        };
        // Vectors beyond XMM5 are passed indirectly.
        let kind = if ty.bytes() > 16 {
            // The SysV assembly adapter moves the pointed-to value to
            // YMM/ZMM. Preserve the same positional register in CLIF.
            if i < 6 {
                plan.registers.push((i, u64::from(ty.bytes())));
                VectorArg::WideRegister
            } else {
                VectorArg::WideSpill(ty.bytes())
            }
        } else if ty.is_vector() && i >= 6 {
            VectorArg::Spill(ty)
        } else {
            signature[index] = param;
            VectorArg::Direct
        };
        positions.push((index, kind));
    }
    if adapted_register(&abi.ret) {
        plan.result = abi.ret.layout.size.bytes();
        if !matches!(plan.result, 32 | 64) {
            tcx.dcx().fatal("unsupported vectorcall result width");
        }
        // Private slot used by the adapter, outside the public stack area.
        positions.push((signature.len(), VectorArg::Direct));
        signature.push(AbiParam::special(
            types::I64,
            ArgumentPurpose::StructArgument(8),
        ));
    }
    Some(VectorCall {
        signature,
        positions,
        plan,
    })
}

impl VectorCall {
    fn incoming(self, fx: &mut FunctionCx<'_, '_, '_>, args: &[Value]) -> Vec<Value> {
        self.positions
            .into_iter()
            .map(|(index, indirect)| {
                let value = args[index];
                match indirect {
                    VectorArg::Spill(ty) => {
                        fx.bcx.ins().load(ty, MemFlagsData::trusted(), value, 0)
                    }
                    VectorArg::WideRegister => codegen_bitcast(fx, types::I64, value),
                    VectorArg::WideSpill(_) | VectorArg::Direct => value,
                }
            })
            .collect()
    }

    fn outgoing(self, fx: &mut FunctionCx<'_, '_, '_>, args: &[Value]) -> Vec<Value> {
        assert_eq!(self.positions.len(), args.len());
        let zero = fx.bcx.ins().iconst(types::I64, 0);
        let fp_zero = codegen_bitcast(fx, types::F64, zero);
        let mut values = vec![zero; self.signature.len()];
        values[6..14].fill(fp_zero);
        for ((index, indirect), &value) in self.positions.into_iter().zip(args) {
            values[index] = match indirect {
                VectorArg::Spill(_) => {
                    let slot = fx.create_stack_slot(16, 16);
                    slot.store(fx, value, MemFlagsData::trusted());
                    slot.get_addr(fx)
                }
                VectorArg::WideRegister => codegen_bitcast(fx, types::F64, value),
                VectorArg::WideSpill(bytes) => {
                    // Give the callee an aligned private copy even if the
                    // caller read the vector from a packed aggregate.
                    let dst = fx.create_stack_slot(bytes, bytes).get_addr(fx);
                    fx.bcx.emit_small_memory_copy(
                        fx.target_config,
                        dst,
                        value,
                        u64::from(bytes),
                        bytes as u8,
                        1,
                        true,
                        MemFlagsData::trusted(),
                    );
                    dst
                }
                VectorArg::Direct => value,
            };
        }
        values
    }
}

pub(crate) fn vectorcall_symbol<'tcx>(
    tcx: TyCtxt<'tcx>,
    instance: Instance<'tcx>,
) -> ty::SymbolName<'tcx> {
    let symbol = tcx.symbol_name(instance);
    let id = instance.def_id();
    if !matches!(
        tcx.def_kind(id),
        rustc_hir::def::DefKind::Fn | rustc_hir::def::DefKind::AssocFn
    ) || !matches!(
        tcx.fn_sig(id).skip_binder().abi(),
        ExternAbi::Vectorcall { .. }
    ) {
        return symbol;
    }
    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(instance, ty::List::empty());
    // Decorate by the lowered parameter widths excluding the hidden result
    // pointer. Direct SIMD vectors count at their full width, even if spilled.
    let bytes: u32 = abi
        .args
        .iter()
        .flat_map(|arg| arg.get_abi_param(tcx))
        .map(|param| param.value_type.bytes().next_multiple_of(8))
        .sum();
    ty::SymbolName::new(tcx, &format!("{}@@{bytes}", symbol.name))
}
