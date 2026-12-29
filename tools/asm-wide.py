"""Transfer AVX and AVX-512 asm operands without creating wide CLIF values."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/inline_asm.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift SIMD asm lowering near {old[:64]!r}")
    text = text.replace(old, new)


replace('''    let operands = operands
        .iter()
        .map(|operand| match *operand {''', '''    // Evaluating an uninhabited input cannot reach the assembly or any
    // successor, including an unwind edge. A place copy of ! can survive
    // MIR simplification, but it cannot be loaded into a CLIF register.
    if operands.iter().any(|operand| {
        let value = match operand {
            InlineAsmOperand::In { value, .. } => value,
            InlineAsmOperand::InOut { in_value, .. } => in_value,
            _ => return false,
        };
        fx.layout_of(fx.monomorphize(value.ty(fx.mir, fx.tcx))).is_uninhabited()
    }) {
        fx.bcx.ins().trap(TrapCode::user(1 /* unreachable */).unwrap());
        return;
    }

    // CLIF x86-64 cannot legalize a 256/512-bit SSA value. Keep the
    // first word in the usual input operand and store the rest at offsets
    // within the same register slot. Move bit patterns, including NaNs.
    let mut extra_words = Vec::new();
    let mut input = |fx: &mut FunctionCx<'_, '_, 'tcx>, index, value| {
        let value = crate::base::codegen_operand(fx, value);
        let bytes = value.layout().size.bytes();
        if bytes <= 16 {
            return value.load_scalar(fx);
        }
        assert!(matches!(bytes, 32 | 64));
        let ptr = value.force_stack(fx).0;
        let flags = MemFlagsData::new().with_notrap();
        for offset in (8..bytes).step_by(8) {
            let word = ptr.offset_i64(fx, offset as i64).load(fx, types::I64, flags);
            extra_words.push((index, Size::from_bytes(offset), word));
        }
        ptr.load(fx, types::I64, flags)
    };
    let operands = operands
        .iter()
        .enumerate()
        .map(|(i, operand)| match *operand {''')
for name in ("value", "in_value"):
    replace(f"crate::base::codegen_operand(fx, {name}).load_scalar(fx)", f"input(fx, i, {name})")
replace("emit_inline_asm(fx, template, &operands, options);",
        "emit_inline_asm(fx, template, &operands, options, &extra_words);")
replace("emit_inline_asm(fx, template, operands, options);",
        "emit_inline_asm(fx, template, operands, options, &[]);")
replace('''    options: InlineAsmOptions,
) -> Pointer {''', '''    options: InlineAsmOptions,
    extra_words: &[(usize, Size, Value)],
) -> Pointer {''')
anchor = "    call_inline_asm(fx, &asm_name, asm_gen.stack_slot_size, inputs, outputs)"
replace(anchor, '''    for &(i, offset, word) in extra_words {
        inputs.push((asm_gen.stack_slots_input[i].unwrap() + offset, word));
    }
''' + anchor)
anchor = "        let ty = if place.layout().ty.is_simd() {"
replace(anchor, '''        let bytes = place.layout().size.bytes();
        if bytes > 16 {
            assert!(matches!(bytes, 32 | 64));
            let dest = place.to_ptr();
            let flags = MemFlagsData::new().with_notrap();
            for delta in (0..bytes).step_by(8) {
                let word = stack_slot.offset_i64(fx, (offset.bytes() + delta) as i64)
                    .load(fx, types::I64, flags);
                dest.offset_i64(fx, delta as i64).store(fx, word, flags);
            }
            continue;
        }
''' + anchor)
# A MaybeUninit SIMD output has a wrapper ADT type. Recover the inner
# vector's lane type before selecting the register representation.
replace(anchor, """        let operand_ty = match place.layout().ty.kind() {
            ty::Adt(adt, args) if fx.tcx.is_lang_item(adt.did(), LangItem::MaybeUninit) => args.type_at(0),
            _ => place.layout().ty,
        };
        let ty = if operand_ty.is_simd() {""")
replace("place.layout().ty.simd_size_and_type(fx.tcx)", "operand_ty.simd_size_and_type(fx.tcx)")
source.write_text(text)
