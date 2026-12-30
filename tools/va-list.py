"""Lower Win64 and AMD64 SysV variadic definitions and VaList::next_arg."""

import sys
from pathlib import Path

src = Path(sys.argv[1]) / "src"
abi = src / "abi/mod.rs"
intrinsics = src / "intrinsics/mod.rs"


def replace(text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift source near {old[:64]!r}")
    return text.replace(old, new)


prelude = r'''// Capture the remaining SysV register banks as ordinary incoming CLIF
// parameters. StructArgument is lowered to the address of an incoming
// stack slot. A zero-sized slot after all fixed arguments gives us the
// overflow cursor, even when there are no stack arguments to read.
fn prepare_va_list(fx: &mut FunctionCx<'_, '_, '_>) -> (usize, usize, bool) {
    let sig = &mut fx.bcx.func.signature;
    if fx.tcx.sess.target.arch == Arch::X86_64 && fx.tcx.sess.target.is_like_windows
        && fx.pointer_type == types::I64 && sig.call_conv == CallConv::WindowsFastcall
        && matches!(fx.fn_abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::Win64))
    {
        if sig.params.iter().any(|p| {
            let ty = p.value_type;
            ty.bytes() > 8 || !(ty.is_int() || ty.is_float())
                || matches!(p.purpose, ArgumentPurpose::StructArgument(_))
        }) {
            fx.tcx.dcx().span_fatal(fx.mir.span, "unsupported Win64 variadic fixed argument");
        }
        if adapted_register(&fx.fn_abi.ret) {
            // The SEH adapter already homed all remaining GPRs in the
            // original caller frame. Read its explicit cursor after the
            // private result pointer as an all-stack suffix.
            sig.params.push(AbiParam::new(types::I64));
            return (4, 0, false);
        }
        // Count positional slots including a possible hidden result pointer.
        let used = sig.params.len().min(4);
        sig.params.extend((used..4).map(|_| AbiParam::new(types::I64)));
        sig.params.push(AbiParam::special(types::I64, ArgumentPurpose::StructArgument(0)));
        return (used, 0, false);
    }
    if fx.tcx.sess.target.arch != Arch::X86_64
        || !(fx.tcx.sess.target.os == rustc_target::spec::Os::Linux || rustle_local_sysv(fx.tcx))
        || fx.pointer_type != types::I64
        || sig.call_conv != CallConv::SystemV
        || fx.fn_abi.conv != CanonAbi::C
    {
        fx.tcx.dcx().span_fatal(fx.mir.span, "Unsupported variadic function ABI");
    }
    let (mut gp, mut fp) = (0usize, 0usize);
    for p in &sig.params {
        if matches!(p.purpose, ArgumentPurpose::StructArgument(_)) {
            continue;
        }
        let ty = p.value_type;
        // Sub-128-bit SIMD arguments also consume one XMM register.
        if ty.is_float() || (ty.is_vector() && ty.bytes() <= 16) {
            fp += 1;
        } else if ty.is_int() {
            gp += if ty == types::I128 { 2 } else { 1 };
        } else {
            fx.tcx.dcx().span_fatal(fx.mir.span, "Unsupported variadic fixed argument");
        }
    }
    let (gp, fp) = (gp.min(6), fp.min(8));
    sig.params.extend((gp..6).map(|_| AbiParam::new(types::I64)));
    sig.params.extend((fp..8).map(|_| AbiParam::new(types::I64X2)));
    let wrapped = rustle_stack_fixes(fx.tcx, fx.fn_abi).2.needed();
    let bytes = if wrapped { 8 } else { 0 };
    sig.params.push(AbiParam::special(types::I64, ArgumentPurpose::StructArgument(bytes)));
    (gp, fp, wrapped)
}

fn init_va_list(
    fx: &mut FunctionCx<'_, '_, '_>,
    place: CPlace<'_>,
    (gp, fp, wrapped): (usize, usize, bool),
    params: &mut impl Iterator<Item = Value>,
) {
    if fx.tcx.sess.target.arch == Arch::X86_64 && fx.tcx.sess.target.is_like_windows {
        // The caller reserved a home slot for each of the first four arguments.
        // Save only the unused GPRs, directly before the unnamed stack suffix.
        assert_eq!(place.layout().size.bytes(), 8);
        let flags = MemFlagsData::trusted();
        let regs: Vec<_> = params.by_ref().take(4 - gp).collect();
        let stack = params.next().unwrap();
        let start = fx.bcx.ins().iadd_imm_u(stack, (gp as i64 - 4) * 8);
        for (i, reg) in regs.into_iter().enumerate() {
            fx.bcx.ins().store(flags, reg, start, (i * 8) as i32);
        }
        let base = place.to_ptr().get_addr(fx);
        fx.bcx.ins().store(flags, start, base, 0);
        return;
    }
    // SysV's save area contains six 8-byte GPR slots and eight 16-byte
    // XMM slots. A forwarded va_list may read all 128 bits using va_arg.
    assert_eq!(place.layout().size.bytes(), 24);
    let base = place.to_ptr().get_addr(fx);
    let area = fx.create_stack_slot(176, 16).get_addr(fx);
    let flags = MemFlagsData::trusted();
    for offset in (gp..6).map(|i| 8 * i).chain((fp..8).map(|i| 48 + 16 * i)) {
        fx.bcx.ins().store(flags, params.next().unwrap(), area, offset as i32);
    }
    let gp_offset = fx.bcx.ins().iconst(types::I32, (8 * gp) as i64);
    let fp_offset = fx.bcx.ins().iconst(types::I32, (48 + 16 * fp) as i64);
    fx.bcx.ins().store(flags, gp_offset, base, 0);
    fx.bcx.ins().store(flags, fp_offset, base, 4);
    let mut overflow = params.next().unwrap();
    if wrapped {
        overflow = fx.bcx.ins().load(types::I64, flags, overflow, 0);
    }
    fx.bcx.ins().store(flags, overflow, base, 8);
    fx.bcx.ins().store(flags, area, base, 16);
}

'''
text = abi.read_text()
anchor = "pub(crate) fn codegen_fn_prelude<'tcx>"
text = replace(text, anchor, prelude + anchor)
anchor = "    fx.bcx.append_block_params_for_function_params(start_block);"
text = replace(text, anchor, """    let fixed_count = fx.bcx.func.signature.params.len();
    let va_regs = fx.fn_abi.c_variadic.then(|| prepare_va_list(fx));
""" + anchor)
text = replace(
    text,
    '''    // FIXME implement variadics in cranelift
    if fx.fn_abi.c_variadic {
        fx.tcx.dcx().span_fatal(
            fx.mir.span,
            "Defining variadic functions is not yet supported by Cranelift",
        );
    }''',
    '''    // The last MIR parameter of a variadic definition is the VaList
    // local, which is not passed by the caller.
    let fixed = fx.mir.arg_count - usize::from(va_regs.is_some());''',
)
text = replace(text, "        .args_iter()\n", "        .args_iter()\n        .take(fixed)\n")
check = '    assert!(block_params_iter.next().is_none(), "arg_value left behind");'
text = replace(text, check + "\n", "")
anchor = "    for local in fx.mir.vars_and_temps_iter() {"
text = replace(
    text,
    anchor,
    '''    if let Some(regs) = va_regs {
        let local = fx.mir.args_iter().last().unwrap();
        let ty = fx.monomorphize(fx.mir.local_decls[local].ty);
        let layout = fx.layout_of(ty);
        let place = make_local_place(fx, local, layout, false);
        init_va_list(fx, place, regs, &mut block_params_iter);
        assert_eq!(fx.local_map.push(place), local);
    }
''' + check + "\n\n" + anchor,
)

intr = replace(
    intrinsics.read_text(),
    '''        // FIXME implement variadics in cranelift
        sym::va_arg => {
            fx.tcx.dcx().span_fatal(
                source_info.span,
                "Defining variadic functions is not yet supported by Cranelift",
            );
        }''',
    '''        sym::va_arg => {
            use rustc_target::spec::{Arch, Os};
            intrinsic_args!(fx, args => (ap); intrinsic);
            let ty = fx.clif_type(ret.layout().ty);
            if fx.tcx.sess.target.arch != Arch::X86_64
                || !(fx.tcx.sess.target.os == Os::Linux || fx.tcx.sess.target.is_like_windows
                    || crate::abi::rustle_local_sysv(fx.tcx))
                || fx.pointer_type != types::I64
                || !matches!(ty, Some(types::I32 | types::I64 | types::I128 | types::F64 | types::F128))
            {
                fx.tcx.dcx().span_fatal(source_info.span, "Unsupported va_arg type or target");
            }
            let ty = ty.unwrap();
            let base = ap.load_scalar(fx);
            let flags = MemFlagsData::trusted();
            let value = if fx.tcx.sess.target.is_like_windows {
                let cursor = fx.bcx.ins().load(types::I64, flags, base, 0);
                let address = if ty.bytes() > 8 {
                    fx.bcx.ins().load(types::I64, flags, cursor, 0)
                } else {
                    cursor
                };
                let value = fx.bcx.ins().load(ty, MemFlagsData::new().with_notrap(), address, 0);
                let next = fx.bcx.ins().iadd_imm_u(cursor, 8);
                fx.bcx.ins().store(flags, next, base, 0);
                value
            } else {
                let (field, limit, stride) = match ty {
                    types::F64 | types::F128 => (4, 176, 16),
                    // Require a complete pair of GPR slots. Leave a single
                    // remaining slot available for the next scalar.
                    types::I128 => (0, 40, 16),
                    _ => (0, 48, 8),
                };
                let cursor = fx.bcx.ins().load(types::I32, flags, base, field);
                let stack = fx.bcx.ins().load(types::I64, flags, base, 8);
                let save = fx.bcx.ins().load(types::I64, flags, base, 16);
                let in_reg = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, cursor, limit);
                let offset = fx.bcx.ins().uextend(types::I64, cursor);
                let reg = fx.bcx.ins().iadd(save, offset);
                // A 128-bit stack argument starts on a 16-byte boundary.
                // The integer register save area only guarantees 8-byte
                // alignment. Do not advance the stack cursor for a register.
                let (overflow, bytes) = if ty.bytes() == 16 {
                    let rounded = fx.bcx.ins().iadd_imm_u(stack, 15);
                    (fx.bcx.ins().band_imm_u(rounded, -16i64), 16)
                } else {
                    (stack, 8)
                };
                let addr = fx.bcx.ins().select(in_reg, reg, overflow);
                let value = fx.bcx.ins().load(ty, MemFlagsData::new().with_notrap(), addr, 0);
                let next = fx.bcx.ins().iadd_imm_u(cursor, stride);
                let next = fx.bcx.ins().select(in_reg, next, cursor);
                fx.bcx.ins().store(flags, next, base, field);
                let popped = fx.bcx.ins().iadd_imm_u(overflow, bytes);
                let popped = fx.bcx.ins().select(in_reg, stack, popped);
                fx.bcx.ins().store(flags, popped, base, 8);
                value
            };
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
        }''',
)
abi.write_text(text)
intrinsics.write_text(intr)
