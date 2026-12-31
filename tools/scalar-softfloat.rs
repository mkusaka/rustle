// Soft-float ABIs carry scalar FP bits in integer registers. Keep
// nominal CLIF types while building MIR places and calls. Once all blocks
// are sealed, rewrite both sides of each call and each SSA edge together.
fn rustle_lower_softfloat(tcx: TyCtxt<'_>, func: &mut cranelift_codegen::ir::Function, name: &str) {
    use cranelift_codegen::ir::{InstructionData as Data, Opcode, ValueDef, types};
    use rustc_data_structures::fx::FxHashMap;

    let f = &mut func.stencil;
    let dfg = &mut f.dfg;
    for sig in std::iter::once(&mut f.signature).chain(dfg.signatures.values_mut()) {
        for param in sig.params.iter_mut().chain(&mut sig.returns) {
            let ty = param.value_type;
            if matches!(ty, types::F16 | types::F32 | types::F64 | types::F128) {
                param.value_type = ty.as_int();
            } else if ty.is_float() || ty.is_vector() {
                tcx.dcx().fatal("Rustle cannot lower floating-point or SIMD soft-float signatures");
            }
        }
    }

    let float = |v| matches!(dfg.value_type(v), types::F16 | types::F32 | types::F64 | types::F128);
    if !dfg.values().any(float) {
        return;
    }
    // Reject operations that need actual FP semantics before changing any
    // SSA type. A bitcast, load, store or select preserves the entire payload.
    for block in f.layout.blocks() {
        for inst in f.layout.block_insts(block) {
            if dfg.inst_values(inst).chain(dfg.inst_results(inst).iter().copied()).any(float)
                && !matches!(dfg.insts[inst].opcode(),
                    Opcode::F16const | Opcode::F32const | Opcode::F64const
                    | Opcode::F128const | Opcode::Bitcast | Opcode::Select
                    | Opcode::Load | Opcode::Store
                    | Opcode::Jump | Opcode::Brif | Opcode::BrTable | Opcode::Return
                    | Opcode::Call | Opcode::CallIndirect | Opcode::TryCall | Opcode::TryCallIndirect
                    | Opcode::ReturnCall | Opcode::ReturnCallIndirect)
            {
                tcx.dcx().fatal(format!("Rustle cannot emit arithmetic on floating-point values on a soft-float target: {:?} in {name}", dfg.insts[inst].opcode()));
            }
        }
    }
    dfg.resolve_all_aliases();
    let mut remap = FxHashMap::default();
    let values: Vec<_> = dfg.values().filter(|&v| {
        dfg.value_is_attached(v) && matches!(dfg.value_type(v), types::F16 | types::F32 | types::F64 | types::F128)
    }).collect();
    for v in values {
        let bits = dfg.value_type(v).as_int();
        let new = match dfg.value_def(v) {
            ValueDef::Param(..) => dfg.replace_block_param(v, bits),
            ValueDef::Result(..) => dfg.replace_result(v, bits),
            ValueDef::Union(..) => unreachable!("union before optimization"),
        };
        remap.insert(v, new);
    }
    if let Some(labels) = &mut dfg.values_labels {
        for (old, new) in &remap {
            if let Some(label) = labels.remove(old) {
                labels.insert(*new, label);
            }
        }
        for label in labels.values_mut() {
            if let cranelift_codegen::ir::ValueLabelAssignments::Alias { value, .. } = label
                && let Some(&new) = remap.get(value)
            {
                *value = new;
            }
        }
    }
    let mut quads = Vec::new();
    for block in f.layout.blocks() {
        for inst in f.layout.block_insts(block) {
            dfg.map_inst_values(inst, |v| remap.get(&v).copied().unwrap_or(v));
            let bits = match dfg.insts[inst] {
                Data::UnaryIeee16 { imm, .. } => i64::from(imm.bits()),
                Data::UnaryIeee32 { imm, .. } => i64::from(imm.bits()),
                Data::UnaryIeee64 { imm, .. } => imm.bits() as i64,
                Data::UnaryConst { opcode: Opcode::F128const, constant_handle } => {
                    let bytes = dfg.constants.get(constant_handle).as_slice();
                    quads.push((inst, u128::from_le_bytes(bytes.try_into().unwrap())));
                    continue;
                }
                _ => continue,
            };
            dfg.insts[inst] = Data::UnaryImm { opcode: Opcode::Iconst, imm: bits.into() };
        }
    }
    // The frontend can synthesize an f128 zero while sealing SSA blocks,
    // even if the Rust function contains no explicit binary128 literals.
    // Keep the remapped result SSA value and split its 128-bit constant.
    for (inst, bits) in quads {
        use cranelift_codegen::cursor::{Cursor, FuncCursor};
        let mut cur = FuncCursor::new(func).at_inst(inst);
        let lo = cur.ins().iconst(types::I64, bits as i64);
        let hi = cur.ins().iconst(types::I64, (bits >> 64) as i64);
        cur.func.dfg.insts[inst] = Data::Binary { opcode: Opcode::Iconcat, args: [lo, hi] };
    }
}
