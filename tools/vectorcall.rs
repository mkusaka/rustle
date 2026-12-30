// On x86-64 Linux, vectorcall uses positional RCX/RDX/R8/R9 and XMM0..5,
// SysV call clobbers and no Windows shadow space. Use unused SysV register
// parameters to select the registers directly. Both ends share this map.
struct VectorCall {
    signature: Vec<AbiParam>,
    // Each original positional parameter and its corresponding CLIF index.
    positions: Vec<(usize, VectorArg)>,
    plan: WideAbi,
    win64: bool,
}

enum VectorArg {
    Direct,
    Spill(Type),
    WideRegister,
    WideSpill(u32),
}

fn vectorcall<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> Option<VectorCall> {
    // Native Windows C and explicit win64 both pass vectors through
    // pointers, even below 128 bits where CLIF would use XMM registers.
    let native = tcx.sess.target.arch == Arch::X86_64
        && tcx.sess.target.is_like_windows && tcx.sess.target.pointer_width == 64;
    let win64 = (abi.conv == CanonAbi::X86(X86Call::Win64) || (native && abi.conv == CanonAbi::C))
        && (adapted_register(&abi.ret)
            || abi.args.iter().any(|arg| {
                matches!(arg.mode, PassMode::Direct(_))
                    && matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. })
            }));
    let native_vector = native && abi.conv == CanonAbi::X86(X86Call::Vectorcall);
    if !win64 && abi.conv != CanonAbi::X86(X86Call::Vectorcall) {
        return None;
    }
    if native && (win64 || native_vector) {
        // Win64 takes wide vector arguments by aligned pointer, with no
        // vector register adapter. Vectorcall also uses a pointer after
        // position five. Direct wide vector returns need a non-leaf adapter.
        if std::iter::once(&abi.ret).chain(abi.args.iter()).any(|arg| {
                adapted_register(arg)
                    && (!matches!(arg.mode, PassMode::Direct(_))
                        || !matches!(arg.layout.size.bytes(), 32 | 64)
                        // LLVM scalarizes 128-bit elements into separate
                        // words or pointers, not one address for the vector.
                        || !matches!(arg.layout.backend_repr,
                            BackendRepr::SimdVector { element, .. }
                                if scalar_to_clif_type(tcx, element).bytes() <= 8))
            })
        {
            tcx.dcx().fatal("wide SIMD by-value ABI requires SysV AMD64");
        }
    } else if tcx.sess.target.arch != Arch::X86_64
        || tcx.sess.target.os != rustc_target::spec::Os::Linux
        || tcx.sess.target.pointer_width != 64
    {
        tcx.dcx().fatal("vectorcall requires x86-64 Linux");
    }
    let (sret, _) = x64_abi_return(tcx, abi);
    // CLIF represents a one-lane half vector as scalar F16. LLVM
    // preserves this SIMD distinction when assigning Win64 by-reference
    // slots and vectorcall spill locations. Keep it across flattening.
    let params = sret.into_iter().map(|p| (p, false)).chain(abi.args.iter().flat_map(|arg| {
        let simd = matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. });
        arg.get_abi_param(tcx).into_iter().map(move |p| (p, simd))
    }));
    // Six GPRs and eight XMM registers. Additional parameters are always
    // stack slots. Positions 4 and 5 have stack slots even when in XMM.
    let mut signature = Vec::new();
    if !win64 && !native_vector {
        signature.extend([AbiParam::new(types::I64); 6]);
        signature.extend([AbiParam::new(types::F64); 8]);
    }
    let mut positions = Vec::new();
    let mut plan = WideAbi::default();
    for (i, (param, simd)) in params.enumerate() {
        let ty = param.value_type;
        let vector = ty.is_vector() || ty == types::F128 || (simd && ty == types::F16);
        if (ty.bytes() > 16 && !(ty.is_vector() && matches!(ty.bytes(), 32 | 64)))
            || ty == types::I128
        {
            tcx.dcx().fatal("unsupported vectorcall parameter width");
        }
        if native_vector {
            let kind = if ty.bytes() > 16 && i < 6 {
                // Preserve the slot until the leaf can load YMMi or ZMMi.
                let mut direct = AbiParam::new(types::F64);
                direct.rustle_vectorcall = true;
                signature.push(direct);
                plan.registers.push((i, u64::from(ty.bytes())));
                VectorArg::WideRegister
            } else if ty.bytes() > 16 {
                signature.push(AbiParam::new(types::I64));
                VectorArg::WideSpill(ty.bytes())
            } else if i < 6 && (ty.is_float() || ty.is_vector()) {
                let mut direct = param;
                direct.rustle_vectorcall = true;
                signature.push(direct);
                VectorArg::Direct
            } else if vector {
                signature.push(AbiParam::new(types::I64));
                VectorArg::Spill(ty)
            } else {
                signature.push(param);
                VectorArg::Direct
            };
            positions.push((i, kind));
            continue;
        }
        if win64 {
            // Win64 takes all wide vectors by pointer. Keep WindowsFastcall
            // for the other parameters, shadow area and nonvolatile registers.
            let kind = if ty.bytes() > 16 {
                signature.push(AbiParam::new(types::I64));
                VectorArg::WideSpill(ty.bytes())
            } else if vector {
                // Even a two-byte SIMD value is passed by pointer to a
                // 16-byte aligned slot on Win64. Scalar halves stay direct.
                signature.push(AbiParam::new(types::I64));
                VectorArg::Spill(ty)
            } else {
                signature.push(param);
                VectorArg::Direct
            };
            positions.push((i, kind));
            continue;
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
        } else if vector && i >= 6 {
            VectorArg::Spill(ty)
        } else {
            signature[index] = param;
            VectorArg::Direct
        };
        positions.push((index, kind));
    }
    if win64 || native_vector {
        // Reserve the four register positions, so that the private target
        // pointer also lands on the stack after the result slot.
        if signature.len() < 4 && adapted_register(&abi.ret) {
            signature.resize(4, AbiParam::new(types::I64));
        }
        plan.stack = 8 * signature.len().max(4) as u64;
    }
    if adapted_register(&abi.ret) {
        plan.result = abi.ret.layout.size.bytes();
        if !matches!(plan.result, 32 | 64) {
            tcx.dcx().fatal("unsupported vectorcall result width");
        }
        // Private slot used by the adapter, outside the public stack area.
        positions.push((signature.len(), VectorArg::Direct));
        // CLIF lowers a StructArgument copy using the callee's memcpy
        // convention. A Win64 memcpy would not match the Linux runtime.
        signature.push(if win64 || native_vector {
            AbiParam::new(types::I64)
        } else {
            AbiParam::special(types::I64, ArgumentPurpose::StructArgument(8))
        });
    }
    Some(VectorCall {
        signature,
        positions,
        plan,
        win64: win64 || native_vector,
    })
}

impl VectorCall {
    fn incoming(self, fx: &mut FunctionCx<'_, '_, '_>, args: &[Value]) -> Vec<Value> {
        // prepare_va_list appends register saves and an overflow cursor to
        // the physical Win64 signature. Remap only the fixed arguments.
        let suffix = if fx.fn_abi.c_variadic { &args[self.signature.len()..] } else { &[] };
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
            .chain(suffix.iter().copied())
            .collect()
    }

    fn outgoing(self, fx: &mut FunctionCx<'_, '_, '_>, args: &[Value]) -> Vec<Value> {
        assert_eq!(self.positions.len(), args.len());
        let zero = fx.bcx.ins().iconst(types::I64, 0);

        let mut values = vec![zero; self.signature.len()];
        if !self.win64 {
            let fp_zero = codegen_bitcast(fx, types::F64, zero);
            values[6..14].fill(fp_zero);
        }
        for ((index, indirect), &value) in self.positions.into_iter().zip(args) {
            values[index] = match indirect {
                VectorArg::Spill(ty) => {
                    let slot = fx.create_stack_slot(16, 16);
                    if ty.bytes() < 16 {
                        // A foreign callee can load a full XMM register.
                        let zero = fx.bcx.ins().iconst(types::I64, 0);
                        slot.store(fx, zero, MemFlagsData::trusted());
                        slot.offset_i64(fx, 8)
                            .store(fx, zero, MemFlagsData::trusted());
                    }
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
    // A leading SOH requests a verbatim assembler name, including for
    // vectorcall. Consume exactly one marker before applying decoration.
    if let Some(name) = symbol.name.strip_prefix('\x01') {
        return ty::SymbolName::new(tcx, name);
    }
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
        .map(|arg| {
            // Scalarized lanes still decorate as one vector.
            if x64_lanes(tcx, arg).is_some() {
                return arg.layout.size.bytes().max(8) as u32;
            }
            arg.get_abi_param(tcx)
                .iter()
                .map(|p| p.value_type.bytes().next_multiple_of(8))
                .sum()
        })
        .sum();
    ty::SymbolName::new(tcx, &format!("{}@@{bytes}", symbol.name))
}

// Win64 variadic callers mirror positional XMM arguments (including fixed
// parameters) into the corresponding integer registers. Count the hidden
// return pointer as a position and leave stack arguments unchanged.
fn win64_mirrors(
    fx: &mut FunctionCx<'_, '_, '_>,
    params: &mut Vec<AbiParam>,
    args: &mut Vec<Value>,
) -> String {
    let mut mirrors = String::new();
    for (index, param) in params.iter().enumerate() {
        let ty = param.value_type;
        // Fixed half arguments occupy the low 16 bits of the positional
        // XMM register. Mirror their bits without widening or rounding.
        if ty.bytes() > 8 || !(ty.is_int() || ty.is_float()) {
            fx.tcx
                .dcx()
                .fatal(format!("unsupported Win64 variadic argument {ty:?}"));
        }
        if index < 4 && ty.is_float() {
            let reg = ["%rcx", "%rdx", "%r8", "%r9"][index];
            mirrors += &format!("movq %xmm{index}, {reg}\n");
        }
    }
    // Put the adapter's private target beyond the four home slots even
    // when the callee has fewer than four parameters.
    while params.len() < 4 {
        params.push(AbiParam::new(types::I64));
        args.push(fx.bcx.ins().iconst(types::I64, 0));
    }
    mirrors
}

// A register argument alone needs just a leaf jump. A wide return must
// be stored before CLIF can issue AVX cleanup, so call with a private
// frame and publish its allocation through the Windows unwind table.
// Load each vector after CLIF has finished preparing arguments, including
// any AVX cleanup. Never issue vzeroupper between these loads and the jump.
fn win64_vector_call(
    fx: &mut FunctionCx<'_, '_, '_>,
    target: CallTarget,
    sig_ref: SigRef,
    mut params: Vec<AbiParam>,
    args: &mut Vec<Value>,
    wide: &WideAbi,
    variadic: bool,
) -> CallTarget {
    let mut sig = fx.bcx.func.dfg.signatures[sig_ref].clone();
    assert_eq!(sig.call_conv, CallConv::WindowsFastcall);
    assert_eq!(params.len(), args.len());

    // Every physical argument consumes one position, including a hidden
    // result pointer and the home slots reserved for XMM4 and XMM5.
    if params.iter().enumerate().any(|(i, p)| {
        matches!(p.purpose, ArgumentPurpose::StructArgument(_))
            || (p.rustle_vectorcall && i >= 6)
            || (!p.rustle_vectorcall && p.value_type.bytes() > 8)
    }) {
        fx.tcx.dcx().fatal("unsupported Windows vectorcall argument layout");
    }
    let mut bytes = Vec::new();
    let (frame, relocs) = if wide.result == 0 {
        (0, Vec::new())
    } else {
        // The private result address occupies the final stack word.
        // Forward only public slots to the native callee.
        let public = params.len() - 1;
        assert!(public >= 4);
        let frame = (public as u64 * 8).next_multiple_of(16) + 8;
        if frame > (i32::MAX as u64 - 16) / 2 {
            fx.tcx.dcx().fatal("Windows SIMD return call exceeds signed stack displacements");
        }
        let frame = frame as u32;
        let relocs = win64_forward_slots(fx.tcx, &mut bytes, frame, &params[..public]);
        (frame, relocs)
    };
    if variadic {
        // The Win64 va_list reads all unnamed words from a contiguous
        // integer save area, even for named or unnamed XMM parameters.
        for (i, param) in params.iter().take(4).enumerate() {
            if param.value_type.is_float() {
                let rex = if i < 2 { 0x48 } else { 0x49 };
                bytes.extend([0x66, rex, 0x0f, 0x7e, [0xc1, 0xca, 0xd0, 0xd9][i]]);
            }
        }
    }
    for &(i, width) in &wide.registers {
        assert!(i < 6 && params[i].rustle_vectorcall);
        let reg = (i as u8) << 3;
        bytes.extend([0x66, 0x48, 0x0f, 0x7e, 0xc0 | reg]); // movq xmmN -> rax
        match width {
            32 => bytes.extend([0xc5, 0xfe, 0x6f, reg]), // vmovdqu (rax) -> ymmN
            64 => bytes.extend([0x62, 0xf1, 0xfe, 0x48, 0x6f, reg]), // vmovdqu64 (rax) -> zmmN
            _ => unreachable!(),
        }
    }
    while params.len() < 4 {
        params.push(AbiParam::new(types::I64));
        args.push(fx.bcx.ins().iconst(types::I64, 0));
    }
    // Keep the target after all public slots, beyond the four home words.
    let offset = i32::try_from((params.len() + 1) * 8).unwrap() + frame as i32;
    if frame == 0 {
        bytes.extend([0xff, 0xa4, 0x24]); // jmp *disp32(%rsp)
        bytes.extend(offset.to_le_bytes());
    } else {
        bytes.extend([0xff, 0x94, 0x24]); // call *disp32(%rsp)
        bytes.extend(offset.to_le_bytes());
        bytes.extend([0x48, 0x8b, 0x84, 0x24]); // mov disp32(%rsp), rax
        bytes.extend((offset - 8).to_le_bytes());
        match wide.result {
            32 => bytes.extend([0xc5, 0xfe, 0x7f, 0]), // vmovdqu ymm0, (rax)
            64 => bytes.extend([0x62, 0xf1, 0xfe, 0x48, 0x7f, 0]), // vmovdqu64 zmm0, (rax)
            _ => unreachable!(),
        }
        bytes.extend([0xc5, 0xf8, 0x77]); // vzeroupper
        win64_restore(&mut bytes, frame);
    }
    let address = match target {
        CallTarget::Direct(func) => fx.bcx.ins().func_addr(types::I64, func),
        CallTarget::Indirect(_, addr) => addr,
    };
    args.push(address);
    params.push(AbiParam::new(types::I64));
    sig.params = params;
    let id = fx.module.declare_anonymous_function(&sig).unwrap();
    fx.module.define_function_bytes(id, 16, &bytes, &relocs).unwrap();
    CallTarget::Direct(fx.module.declare_func_in_func(id, fx.bcx.func))
}
