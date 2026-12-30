// A Windows callee cannot borrow the caller's home space for a vector
// that stays live across a call. Give the private CLIF body its own home
// space, stack arguments and aligned copies of the incoming YMM/ZMM values.
pub(crate) fn win64_vector_entry<'tcx>(
    tcx: TyCtxt<'tcx>,
    instance: Instance<'tcx>,
    entry: &RustleEntry,
    linkage: Linkage,
    module: &mut crate::unwind_module::UnwindModule<cranelift_object::ObjectModule>,
) {
    use cranelift_module::Module;
    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(instance, ty::List::empty());
    let sig = clif_sig_from_fn_abi(tcx, module.target_config().default_call_conv, abi);
    let map = vectorcall(tcx, abi).unwrap();
    assert_eq!(sig.call_conv, CallConv::WindowsFastcall);
    assert!(map.plan.needed());
    let result = map.plan.result;
    let attrs = tcx.codegen_instance_attrs(instance.def);
    if sig.params.iter().enumerate().any(|(i, p)| {
        matches!(p.purpose, ArgumentPurpose::StructArgument(_))
            || (p.rustle_vectorcall && i >= 6)
            || (!p.rustle_vectorcall && p.value_type.bytes() > 8)
    }) {
        tcx.dcx().fatal("unsupported Windows vectorcall entry layout");
    }
    // Reserve room for dynamic alignment without changing RSP after the
    // prologue. Source displacements include both the private frame
    // and a caller argument area no larger than that frame.
    let outgoing = 8 * (sig.params.len().max(4) as u64 + u64::from(abi.c_variadic));
    let space: u64 = map.plan.registers.iter().map(|&(_, width)| width * 2).sum::<u64>() + result * 2;
    let frame = (outgoing + space).next_multiple_of(16) + 8;
    if frame > (i32::MAX as u64 - 16) / 2 {
        tcx.dcx().fatal("Windows vectorcall entry exceeds signed stack displacements");
    }
    let frame = frame as u32;
    let mut code = Vec::new();
    let public = sig.params.len() - usize::from(result != 0);
    let mut relocs = win64_forward_slots(tcx, &mut code, frame, &sig.params[..public]);
    if abi.c_variadic {
        // Unknown trailing arguments remain in the caller's stack. Make
        // the unused home slots contiguous with that stack suffix, then
        // pass its beginning to the private body after the return pointer.
        assert!(result != 0 && map.plan.registers.is_empty());
        let fixed = map.positions.len() - 1;
        let regs = [[0x48, 0x89, 0x8c], [0x48, 0x89, 0x94],
                    [0x4c, 0x89, 0x84], [0x4c, 0x89, 0x8c]];
        for (i, reg) in regs.into_iter().enumerate().skip(fixed) {
            code.extend(reg);
            code.push(0x24);
            code.extend((frame + 8 + i as u32 * 8).to_le_bytes());
        }
        code.extend([0x48, 0x8d, 0x84, 0x24]); // lea first unnamed word, rax
        code.extend((frame + 8 + fixed as u32 * 8).to_le_bytes());
        code.extend([0x48, 0x89, 0x84, 0x24]); // mov rax, private cursor
        code.extend((sig.params.len() as u32 * 8).to_le_bytes());
    }
    let mut slot = outgoing as u32;
    for &(i, width) in &map.plan.registers {
        assert!(i < 6 && sig.params[i].rustle_vectorcall);
        let width = width as u32;
        let reg = (i as u8) << 3;
        win64_aligned_address(&mut code, slot, width);
        match width {
            32 => code.extend([0xc5, 0xfe, 0x7f, reg]), // vmovdqu ymmN -> (rax)
            64 => code.extend([0x62, 0xf1, 0xfe, 0x48, 0x7f, reg]), // vmovdqu64 zmmN -> (rax)
            _ => unreachable!(),
        }
        code.extend([0x66, 0x48, 0x0f, 0x6e, 0xc0 | reg]); // movq rax -> xmmN
        slot += 2 * width;
    }
    if result != 0 {
        assert!(public >= 4);
        // Aligned return storage follows the argument copies. The private
        // body may overwrite its own argument slots, so recompute the
        // address from the unchanged RSP after the call.
        win64_aligned_address(&mut code, slot, result as u32);
        code.extend([0x48, 0x89, 0x84, 0x24]); // mov rax, disp32(%rsp)
        code.extend((public as u32 * 8).to_le_bytes());
    }
    if !map.plan.registers.is_empty() {
        code.extend([0xc5, 0xf8, 0x77]); // vzeroupper after all vector stores
    }
    let body = module.declare_function(&entry.body, Linkage::Local, &sig).unwrap();
    let symbol = vectorcall_symbol(tcx, instance).name;
    let public = module.declare_function(symbol, linkage, &sig).unwrap();
    code.push(0xe8);
    let call = cranelift_module::ModuleReloc {
        offset: code.len() as u32,
        kind: cranelift_codegen::binemit::Reloc::X86CallPCRel4,
        name: body.into(),
        addend: -4,
    };
    code.extend([0; 4]);
    if result != 0 {
        win64_aligned_address(&mut code, slot, result as u32);
        match result {
            32 => code.extend([0xc5, 0xfe, 0x6f, 0]), // vmovdqu (rax), ymm0
            64 => code.extend([0x62, 0xf1, 0xfe, 0x48, 0x6f, 0]), // vmovdqu64 (rax), zmm0
            _ => unreachable!(),
        }
    }
    win64_restore(&mut code, frame);
    let align = attrs.alignment.map_or(16, |align| align.bytes().max(16));
    relocs.push(call);
    module.define_win64_entry(public, &code, &relocs, frame, align);
}

fn win64_forward_slots(
    tcx: TyCtxt<'_>, code: &mut Vec<u8>, frame: u32, params: &[AbiParam],
) -> Vec<cranelift_module::ModuleReloc> {
    let mut relocs = Vec::new();
    if frame >= 4096 {
        // The platform helper preserves positional arguments and probes
        // guard pages while RSP still points at the caller's return PC.
        if crate::rustle_win64_probe(tcx.sess).is_none() {
            tcx.dcx().fatal("Windows vector adapter has no target stack probe");
        }
        code.push(0xb8); // mov eax, frame
        code.extend(frame.to_le_bytes());
        code.push(0xe8); // call __chkstk or ___chkstk_ms
        relocs.push(cranelift_module::ModuleReloc {
            offset: code.len() as u32,
            kind: cranelift_codegen::binemit::Reloc::X86CallPCRel4,
            name: cranelift_module::ModuleRelocTarget::LibCall(
                cranelift_codegen::ir::LibCall::Probestack,
            ),
            addend: -4,
        });
        code.extend([0; 4]);
    }
    code.extend([0x48, 0x81, 0xec]); // sub rsp, frame
    code.extend(frame.to_le_bytes());
    for (i, p) in params.iter().enumerate().skip(4) {
        // Slots four and five may be reserved but contain no stack value.
        if p.rustle_vectorcall {
            continue;
        }
        let offset = i as u32 * 8;
        code.extend([0x4c, 0x8b, 0x94, 0x24]); // mov (rsp + frame + 8 + offset), r10
        code.extend((frame + 8 + offset).to_le_bytes());
        code.extend([0x4c, 0x89, 0x94, 0x24]); // mov r10, (rsp + offset)
        code.extend(offset.to_le_bytes());
    }
    relocs
}

fn win64_restore(code: &mut Vec<u8>, frame: u32) {
    code.extend([0x48, 0x81, 0xc4]); // add rsp, frame
    code.extend(frame.to_le_bytes());
    code.push(0xc3);
}

fn win64_aligned_address(code: &mut Vec<u8>, slot: u32, width: u32) {
    code.extend([0x48, 0x8d, 0x84, 0x24]); // lea (rsp + slot + width - 1), rax
    code.extend((slot + width - 1).to_le_bytes());
    code.extend([0x48, 0x83, 0xe0, -(width as i8) as u8]); // and rax, -width
}
