// Forward a complete byte fill through private, full-size stack copies.
// Block arguments, escaped addresses, secondary accesses and partial copies
// make a slot ineligible. Do not change the last destination or move its store.
fn rustle_forward_fills(f: &mut cranelift_codegen::ir::Function) {
    use cranelift_codegen::ir::{
        ExternalName, Function, Inst, InstructionData as Data, LibCall, Opcode, StackSlot,
        StackSlotKind, Value, ValueDef, types,
    };

    fn def(f: &Function, v: Value) -> Option<Inst> {
        match f.dfg.value_def(f.dfg.resolve_aliases(v)) {
            ValueDef::Result(i, _) => Some(i),
            _ => None,
        }
    }

    fn constant(f: &Function, v: Value) -> Option<u64> {
        if f.dfg.value_type(v) != types::I64 {
            return None;
        }
        match f.dfg.insts[def(f, v)?] {
            Data::UnaryImm {
                opcode: Opcode::Iconst,
                imm,
            } => Some(imm.bits() as u64),
            _ => None,
        }
    }

    fn size(f: &Function, v: Value) -> Option<u64> {
        if let Data::Binary {
            opcode: Opcode::Imul,
            args: [a, b],
        } = f.dfg.insts[def(f, v)?]
        {
            return constant(f, a)?.checked_mul(constant(f, b)?);
        }
        constant(f, v)
    }

    fn builtin(f: &Function, i: Inst, which: LibCall) -> bool {
        matches!(f.dfg.insts[i], Data::Call { opcode: Opcode::Call, func_ref, .. }
            if f.dfg.ext_funcs[func_ref].name == ExternalName::LibCall(which))
    }

    fn slot(f: &Function, v: Value) -> Option<StackSlot> {
        let data = &f.dfg.insts[def(f, v)?];
        if data.opcode() != Opcode::StackAddr || data.load_store_offset() != Some(0) {
            return None;
        }
        data.stack_slot()
    }

    fn forward(f: &mut Function, fill: Inst) -> Option<()> {
        let Data::Call { func_ref, .. } = f.dfg.insts[fill] else {
            return None;
        };
        let [dst, byte, count] = *f.dfg.inst_args(fill) else {
            return None;
        };
        let ss = slot(f, dst)?;
        let data = &f.sized_stack_slots[ss];
        let bytes = u64::from(data.size);
        if data.kind != StackSlotKind::ExplicitSlot || bytes < 4096 || size(f, count)? != bytes {
            return None;
        }
        let block = f.layout.inst_block(fill)?;
        let mut previous = None;
        let mut next = None;
        let mut seen = false;
        for b in f.layout.blocks() {
            for i in f.layout.block_insts(b) {
                seen |= i == fill;
                let inst = &f.dfg.insts[i];
                if inst.stack_slot() == Some(ss)
                    && (inst.opcode() != Opcode::StackAddr || inst.load_store_offset() != Some(0))
                {
                    return None;
                }
                for value in f.dfg.inst_values(i) {
                    let Some(producer) = def(f, value) else {
                        continue;
                    };
                    // Even a memcpy result could expose the stack address.
                    if producer == fill
                        || (builtin(f, producer, LibCall::Memcpy)
                            && slot(f, f.dfg.inst_args(producer)[0]) == Some(ss))
                    {
                        return None;
                    }
                    if f.dfg.insts[producer].stack_slot() != Some(ss) || i == fill {
                        continue;
                    }
                    if !builtin(f, i, LibCall::Memcpy) {
                        return None;
                    }
                    let [to, from, n] = *f.dfg.inst_args(i) else {
                        return None;
                    };
                    if size(f, n)? != bytes {
                        return None;
                    }
                    if slot(f, to) == Some(ss)
                        && b == block
                        && !seen
                        && f.dfg.insts[def(f, from)?].opcode() == Opcode::SymbolValue
                        && previous.is_none()
                    {
                        previous = Some(i);
                    } else if slot(f, from) == Some(ss) && next.is_none() {
                        if b == block {
                            if !seen {
                                return None;
                            }
                        } else {
                            let term = f.layout.last_inst(block)?;
                            if f.dfg.insts[term].opcode() != Opcode::Jump
                                || f.block_successors(block).next() != Some(b)
                                || f.layout.entry_block() == Some(b)
                                || f.layout
                                    .blocks()
                                    .any(|p| p != block && f.block_successors(p).any(|x| x == b))
                            {
                                return None;
                            }
                        }
                        next = Some(i);
                    } else {
                        return None;
                    }
                }
            }
        }
        if let Some(copy) = next {
            // Keep the copy's destination address and return value.
            if let Data::Call {
                func_ref: target, ..
            } = &mut f.dfg.insts[copy]
            {
                *target = func_ref;
            }
            f.dfg.inst_args_mut(copy)[1] = byte;
        }
        if let Some(i) = previous {
            f.layout.remove_inst(i);
        }
        f.layout.remove_inst(fill);
        f.sized_stack_slots[ss].size = 1;
        Some(())
    }

    if !f.sized_stack_slots.values().any(|s| s.size >= 4096) {
        return;
    }
    // Bound work on very large functions. Each successful step retires
    // one slot. Newly forwarded fills are eligible for the next step.
    for _ in 0..16 {
        let candidates = f
            .layout
            .blocks()
            .flat_map(|b| f.layout.block_insts(b))
            .filter(|&i| builtin(f, i, LibCall::Memset))
            .take(16)
            .collect::<Vec<_>>();
        if !candidates.into_iter().any(|i| forward(f, i).is_some()) {
            break;
        }
    }
}
