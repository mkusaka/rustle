// A wrapper call and its prologue change RSP. Lower single register reads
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
        || !options.contains(InlineAsmOptions::NOMEM)
        || options.intersects(InlineAsmOptions::MAY_UNWIND | InlineAsmOptions::NORETURN)
    {
        return false;
    }
    let [
        CInlineAsmOperand::Out {
            reg: InlineAsmRegOrRegClass::RegClass(InlineAsmRegClass::X86(X86InlineAsmRegClass::reg)),
            place: Some(place),
            ..
        },
    ] = operands
    else {
        return false;
    };
    if fx.clif_type(place.layout().ty) != Some(types::I64) {
        return false;
    }
    let [
        Text(prefix),
        Placeholder {
            operand_idx: 0,
            modifier: None | Some('r'),
            ..
        },
        tail @ ..,
    ] = template
    else {
        return false;
    };
    let token = if options.contains(InlineAsmOptions::ATT_SYNTAX) {
        if !tail.is_empty() {
            return false;
        }
        let Some((opcode, args)) = prefix.trim().split_once([' ', '\t']) else {
            return false;
        };
        if !opcode.eq_ignore_ascii_case("movq") && !opcode.eq_ignore_ascii_case("mov") {
            return false;
        }
        let Some(src) = args
            .trim_matches([' ', '\t'])
            .strip_suffix(',')
            .and_then(|arg| arg.strip_prefix('%'))
        else {
            return false;
        };
        src.trim_end_matches([' ', '\t'])
    } else {
        let [Text(suffix)] = tail else { return false };
        if !prefix.ends_with([' ', '\t'])
            || !prefix
                .trim_end_matches([' ', '\t'])
                .trim_start()
                .eq_ignore_ascii_case("mov")
        {
            return false;
        }
        let Some(src) = suffix.trim_start_matches([' ', '\t']).strip_prefix(',') else {
            return false;
        };
        src.trim_start_matches([' ', '\t']).trim_end()
    };
    let value = if token.eq_ignore_ascii_case("rsp") {
        fx.bcx.ins().get_stack_pointer(types::I64)
    } else if token.eq_ignore_ascii_case("rbp") {
        fx.bcx.ins().get_frame_pointer(types::I64)
    } else {
        return false;
    };
    place.write_cvalue(fx, CValue::by_val(value, place.layout()));
    true
}
