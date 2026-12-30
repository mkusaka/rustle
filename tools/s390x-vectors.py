"""Keep short SystemZ SIMD arguments in the vector register bank."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def before(file, anchor, code):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected SystemZ vector insertion point in {file}")
    path.write_text(text.replace(anchor, code + "\n" + anchor))


with (src / "abi/mod.rs").open("a") as f:
    f.write("""
// After v31 a short vector occupies eight bytes at the left edge of
// its stack slot. Transport just that word as raw F64 bits. All four
// FP argument registers must be occupied first: move any later register
// FP arguments forward in their original order, then fill any unused
// registers. No actual spill can move relative to another stack argument.
fn rustle_z_spills<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    fixes: &mut Vec<(usize, RustleStackFix)>,
) {
    let mut index = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
    let (mut fp, mut vr) = (0, 0);
    let mut moves = Vec::new();
    for arg in abi.args.iter() {
        for param in arg.get_abi_param(tcx) {
            if param.value_type.is_vector() {
                vr += 1;
                if vr > 8 && rustle_z_short(tcx, arg) {
                    fixes.push((index, RustleStackFix::ZShort));
                }
            } else if param.value_type.is_float() && fp < 4 {
                if let Some(&(start, _)) = fixes.first() {
                    moves.push((start + moves.len(), RustleStackFix::ZMoveFp(index)));
                }
                fp += 1;
            }
            index += 1;
        }
    }
    if let Some(&(start, _)) = fixes.first() {
        let padding = start + moves.len();
        moves.extend((fp..4).map(|_| (padding, RustleStackFix::SkipV)));
        // Entry decodes in forward order. Calls apply the inverse.
        moves.reverse();
        moves.append(fixes);
        *fixes = moves;
    }
}

fn rustle_z_vector<'tcx>(arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>) -> bool {
    match &arg.mode {
        PassMode::Direct(_) => matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. }),
        PassMode::Cast { cast, .. } => cast.prefix.is_empty() && cast.rest_offset.is_none()
            && matches!(cast.rest.unit.kind, rustc_abi::RegKind::Vector { .. })
            && cast.rest.unit.size == arg.layout.size && cast.rest.total == arg.layout.size,
        _ => false,
    }
}

fn rustle_z_short<'tcx>(tcx: TyCtxt<'tcx>, arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>) -> bool {
    tcx.sess.target.arch == Arch::S390x && tcx.sess.target.os == rustc_target::spec::Os::Linux
        && matches!(arg.layout.size.bytes(), 1 | 2 | 4 | 8) && rustle_z_vector(arg)
}

// V24..V31 hold the first eight vector arguments. The most significant
// bytes are live, in memory order. Keep the compiler's 128-bit carrier
// confined to a scratch slot so no adjacent user bytes are touched.
fn rustle_z_send<'tcx>(fx: &mut FunctionCx<'_, '_, 'tcx>, value: CValue<'tcx>) -> Value {
    let slot = fx.create_stack_slot(16, 16);
    let zero = fx.bcx.ins().iconst(types::I64, 0);
    slot.store(fx, zero, MemFlagsData::trusted());
    slot.offset_i64(fx, 8).store(fx, zero, MemFlagsData::trusted());
    CPlace::for_ptr(slot, value.layout()).write_cvalue(fx, value);
    slot.load(fx, types::I8X16, MemFlagsData::trusted())
}

fn rustle_z_receive<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, layout: TyAndLayout<'tcx>, value: Value,
) -> CValue<'tcx> {
    let slot = fx.create_stack_slot(16, 16);
    slot.store(fx, value, MemFlagsData::trusted());
    CValue::by_ref(slot, layout)
}
""")

# On the fixed C ABI, keep the widening strictly register-only. Variadic
# vectors have separate stack rules and are not handled by this adapter.
before("abi/mod.rs", "    for (index, fix) in rustle_stack_fixes(tcx, abi).0.into_iter().rev() {", """
    if tcx.sess.target.arch == Arch::S390x {
        for (index, arg) in abi.args.iter().filter(|arg| rustle_z_vector(arg)).enumerate() {
            if abi.c_variadic || (abi.conv != CanonAbi::C && index >= 8 && rustle_z_short(tcx, arg)) {
                tcx.dcx().fatal("unsupported SystemZ vector stack or variadic argument");
            }
        }
    }""")
mode = "abi/pass_mode.rs"
before(mode, "        if super::aarch64_lane(tcx, self).is_some() {\n            return smallvec!", """
        if super::rustle_z_short(tcx, self) {
            return smallvec![AbiParam::new(types::I8X16)];
        }""")
before(mode, "        if super::aarch64_lane(tcx, self).is_some() {\n            return (None,", """
        if super::rustle_z_short(tcx, self) {
            return (None, vec![AbiParam::new(types::I8X16)]);
        }""")
before(mode, "    if let Some(ty) = super::aarch64_lane(fx.tcx, arg_abi) {\n        return smallvec!", """
    if super::rustle_z_short(fx.tcx, arg_abi) {
        return smallvec![super::rustle_z_send(fx, arg)];
    }""")
before(mode, "    let value = match arg_abi.mode {", """
    if super::rustle_z_short(fx.tcx, arg_abi) {
        let value = super::rustle_z_receive(fx, arg_abi.layout, block_params[0]);
        return Some(ArgValue { value, is_underaligned_pointee: false });
    }""")
before("abi/returning.rs", "    if let Some(ty) = super::aarch64_lane(fx.tcx, ret_arg_abi) {", """
    if super::rustle_z_short(fx.tcx, ret_arg_abi) {
        let result = f(fx, None);
        let value = super::rustle_z_receive(fx, ret_arg_abi.layout, result[0]);
        ret_place.write_cvalue(fx, value);
        return;
    }""")
before("abi/returning.rs", "    if let Some(ty) = super::aarch64_lane(fx.tcx, &fx.fn_abi.ret) {", """
    if super::rustle_z_short(fx.tcx, &fx.fn_abi.ret) {
        let value = fx.get_local_place(RETURN_PLACE).to_cvalue(fx);
        let result = super::rustle_z_send(fx, value);
        fx.bcx.ins().return_(&[result]);
        return;
    }""")
