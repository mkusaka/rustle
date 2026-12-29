// A wrapper call and its prologue change RSP. Lower one or two register reads
// with no memory effects directly in the caller. CLIF always preserves RBP
// on x86-64. Keep all other templates on the full assembly path.
fn rustle_frame_read<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    template: &[InlineAsmTemplatePiece],
    operands: &[CInlineAsmOperand<'tcx>],
    options: InlineAsmOptions,
) -> bool {
    use InlineAsmTemplatePiece::{Placeholder, String as Text};
    if fx.tcx.sess.target.arch != Arch::X86_64
        || !matches!(operands.len(), 1 | 2)
        || !options.contains(InlineAsmOptions::NOMEM)
        || options.intersects(InlineAsmOptions::MAY_UNWIND | InlineAsmOptions::NORETURN)
    {
        return false;
    }
    let mut places = [None; 2];
    for (slot, operand) in places.iter_mut().zip(operands) {
        let CInlineAsmOperand::Out {
            reg: InlineAsmRegOrRegClass::RegClass(InlineAsmRegClass::X86(X86InlineAsmRegClass::reg)),
            place: Some(place),
            ..
        } = operand
        else {
            return false;
        };
        if fx.clif_type(place.layout().ty) != Some(types::I64) {
            return false;
        }
        *slot = Some(place);
    }

    // Multiple asm! strings produce adjacent literal pieces, including a
    // separate newline. Keep the actual placeholders distinct from literals.
    let mut parts = [String::new(), String::new(), String::new()];
    let mut order = [0; 2];
    let mut count = 0;
    for piece in template {
        match piece {
            Text(s) => parts[count].push_str(s),
            Placeholder { operand_idx, modifier: None | Some('r'), .. }
                if count < operands.len() && *operand_idx < operands.len() =>
            {
                order[count] = *operand_idx;
                count += 1;
            }
            _ => return false,
        }
    }
    if count != operands.len() || (count == 2 && order[0] == order[1]) {
        return false;
    }
    let (suffix, next) = if count == 2 {
        let Some(pair) = parts[1].split_once(['\n', ';']) else { return false };
        pair
    } else {
        (parts[1].as_str(), "")
    };
    let att = options.contains(InlineAsmOptions::ATT_SYNTAX);
    let Some(first) = rustle_reads_rbp(&parts[0], suffix, att) else { return false };
    let mut frame = [false; 2];
    frame[order[0]] = first;
    if count == 2 {
        let Some(second) = rustle_reads_rbp(next, &parts[2], att) else { return false };
        if first == second {
            return false;
        }
        frame[order[1]] = second;
    }

    // Only emit after checking the entire template, in operand write order.
    for (place, read_frame) in places.into_iter().flatten().zip(frame) {
        let value = if read_frame {
            fx.bcx.ins().get_frame_pointer(types::I64)
        } else {
            fx.bcx.ins().get_stack_pointer(types::I64)
        };
        place.write_cvalue(fx, CValue::by_val(value, place.layout()));
    }
    true
}

// Match one complete MOV. Some(false) means RSP, Some(true) means RBP.
fn rustle_reads_rbp(prefix: &str, suffix: &str, att: bool) -> Option<bool> {
    let token = if att {
        if !suffix.trim().is_empty() {
            return None;
        }
        let (opcode, args) = prefix.trim().split_once([' ', '\t'])?;
        if !opcode.eq_ignore_ascii_case("movq") && !opcode.eq_ignore_ascii_case("mov") {
            return None;
        }
        args.trim_matches([' ', '\t'])
            .strip_suffix(',')?
            .strip_prefix('%')?
            .trim_end_matches([' ', '\t'])
    } else {
        if !prefix.ends_with([' ', '\t'])
            || !prefix
                .trim_end_matches([' ', '\t'])
                .trim_start()
                .eq_ignore_ascii_case("mov")
        {
            return None;
        }
        suffix
            .trim_start_matches([' ', '\t'])
            .strip_prefix(',')?
            .trim_start_matches([' ', '\t'])
            .trim_end()
    };
    if token.eq_ignore_ascii_case("rsp") {
        Some(false)
    } else if token.eq_ignore_ascii_case("rbp") {
        Some(true)
    } else {
        None
    }
}
