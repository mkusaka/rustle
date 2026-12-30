"""Linux s390x C variadic calls and scalar VaList traversal."""
from pathlib import Path
import sys

root = Path(sys.argv[1]) / "src"


def inject(file, anchor, body):
    path = root / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected s390x va_list anchor in {file}")
    path.write_text(text.replace(anchor, body))


# get_frame_pointer on SystemZ reads the backchain, i.e. the incoming SP.
anchor = "    let preserve_frame_pointer = sess.target.arch == rustc_target::spec::Arch::X86_64"
inject("lib.rs", anchor, anchor + """
        || sess.opts.target_triple.to_string() == "s390x-unknown-linux-gnu" """.rstrip())
anchor = "fn prepare_va_list(fx: &mut FunctionCx<'_, '_, '_>) -> (usize, usize, bool) {"
inject("abi/mod.rs", anchor, anchor + """
    if fx.tcx.sess.opts.target_triple.to_string() == "s390x-unknown-linux-gnu"
        && fx.fn_abi.conv == CanonAbi::C
    {
        // r2..r6 include any hidden result pointer. f0/f2/f4/f6 are
        // allocated independently. Capture the unused registers before
        // the body can overwrite them.
        let sig = &mut fx.bcx.func.signature;
        let (mut gp, mut fp) = (0usize, 0usize);
        for param in &sig.params {
            match param.value_type {
                types::I8 | types::I16 | types::I32 | types::I64 => gp += 1,
                types::F32 | types::F64 => fp += 1,
                _ => fx.tcx.dcx().span_fatal(fx.mir.span, "unsupported s390x variadic fixed argument"),
            }
        }
        let (gp, fp) = (gp.min(5), fp.min(4));
        sig.params.extend((gp..5).map(|_| AbiParam::new(types::I64)));
        sig.params.extend((fp..4).map(|_| AbiParam::new(types::F64)));
        return (gp, fp, false);
    }""")
anchor = "    // SysV's save area contains six 8-byte GPR slots and eight 16-byte"
inject("abi/mod.rs", anchor, """
    if fx.tcx.sess.target.arch == Arch::S390x {
        assert_eq!(place.layout().size.bytes(), 32);
        let flags = MemFlagsData::trusted();
        let base = place.to_ptr().get_addr(fx);
        let area = fx.create_stack_slot(160, 8).get_addr(fx);
        for offset in (gp..5).map(|i| 16 + 8 * i).chain((fp..4).map(|i| 128 + 8 * i)) {
            fx.bcx.ins().store(flags, params.next().unwrap(), area, offset as i32);
        }
        let spilled = fx.bcx.func.signature.params.len() - 9;
        let frame = fx.bcx.ins().get_frame_pointer(types::I64);
        let stack = fx.bcx.ins().iadd_imm_u(frame, 160 + 8 * spilled as i64);
        let gpr = fx.bcx.ins().iconst(types::I64, gp as i64);
        let fpr = fx.bcx.ins().iconst(types::I64, fp as i64);
        fx.bcx.ins().store(flags, gpr, base, 0);
        fx.bcx.ins().store(flags, fpr, base, 8);
        fx.bcx.ins().store(flags, stack, base, 16);
        fx.bcx.ins().store(flags, area, base, 24);
        return;
    }
""" + anchor)
anchor = "        // Check all parameters are integers."
inject("abi/mod.rs", anchor, """
        if fx.tcx.sess.opts.target_triple.to_string() == "s390x-unknown-linux-gnu" && fn_abi.c_variadic {
            if abi_params.len() != call_args.len() || abi_params.iter().any(|p|
                !matches!(p.value_type, types::I8 | types::I16 | types::I32 | types::I64 | types::F32 | types::F64))
            {
                fx.tcx.dcx().span_fatal(source_info.span, "unsupported s390x variadic argument");
            }
            return rustle_variadic_target(fx, target, sig_ref, abi_params);
        }
""" + anchor)
anchor = "            if matches!(spec.arch, Arch::AArch64 | Arch::RiscV64) && fx.pointer_type == types::I64"
inject("intrinsics/mod.rs", anchor, """
            if fx.tcx.sess.opts.target_triple.to_string() == "s390x-unknown-linux-gnu" {
                let ty = match ty {
                    Some(t @ (types::I32 | types::I64 | types::F64)) => t,
                    _ => fx.tcx.dcx().span_fatal(source_info.span, "unsupported s390x va_arg type"),
                };
                let base = ap.load_scalar(fx);
                let flags = MemFlagsData::trusted();
                let (field, limit, start) = if ty.is_float() { (8, 4, 128) } else { (0, 5, 16) };
                let count = fx.bcx.ins().load(types::I64, flags, base, field);
                let stack = fx.bcx.ins().load(types::I64, flags, base, 16);
                let area = fx.bcx.ins().load(types::I64, flags, base, 24);
                let in_reg = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, count, limit);
                let offset = fx.bcx.ins().ishl_imm_u(count, 3);
                let slot = fx.bcx.ins().iadd(area, offset);
                let slot = fx.bcx.ins().iadd_imm_u(slot, start);
                let addr = fx.bcx.ins().select(in_reg, slot, stack);
                let advanced = fx.bcx.ins().iadd_imm_u(count, 1);
                let advanced = fx.bcx.ins().select(in_reg, advanced, count);
                let next = fx.bcx.ins().iadd_imm_u(stack, 8);
                let next = fx.bcx.ins().select(in_reg, stack, next);
                fx.bcx.ins().store(flags, advanced, base, field);
                fx.bcx.ins().store(flags, next, base, 16);
                // A promoted C int occupies the low half of the slot.
                let value = fx.bcx.ins().load(ty, MemFlagsData::new().with_notrap(), addr,
                    if ty == types::I32 { 4 } else { 0 });
                ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            } else """ + anchor.strip())
