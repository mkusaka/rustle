"""Pass narrow integer and pointer SIMD values through the AAPCS64 FP register bank."""
from pathlib import Path
import sys

root = Path(sys.argv[1]) / "src/abi"


def insert(file, anchor, snippet):
    path = root / (file + ".rs")
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected AArch64 SIMD insertion point in {file}: {anchor!r}")
    path.write_text(text.replace(anchor, snippet + "\n" + anchor))


insert("pass_mode", "        if super::x87_register(self) {\n            return smallvec!", """
        if super::aarch64_lane(tcx, self).is_some() {
            return smallvec![AbiParam::new(types::F64)];
        }""")
insert("pass_mode", "        if super::x87_register(self) {\n            return (None,", """
        if super::aarch64_lane(tcx, self).is_some() {
            return (None, vec![AbiParam::new(types::F64)]);
        }""")
insert("pass_mode", "    assert_assignable(fx, arg.layout().ty, arg_abi.layout.ty, 16);", """
    if let Some(ty) = super::aarch64_lane(fx.tcx, arg_abi) {
        return smallvec![super::aarch64_lane_send(fx, ty, arg)];
    }""")
insert("pass_mode", "    let value = match arg_abi.mode {", """
    if let Some(ty) = super::aarch64_lane(fx.tcx, arg_abi) {
        let bits = super::aarch64_lane_recv(fx, ty, block_params[0]);
        let value = CValue::by_val(bits, arg_abi.layout);
        return Some(ArgValue { value, is_underaligned_pointee: false });
    }""")
insert("returning", "    if indirect_lanes || super::adapted_register(ret_arg_abi) {", """
    if let Some(ty) = super::aarch64_lane(fx.tcx, ret_arg_abi) {
        let result = f(fx, None);
        let bits = super::aarch64_lane_recv(fx, ty, result[0]);
        ret_place.write_cvalue(fx, CValue::by_val(bits, ret_arg_abi.layout));
        return;
    }""")
insert("returning", "    if super::x64_indirect_lanes(fx.tcx, fx.fn_abi) || super::adapted_register(&fx.fn_abi.ret) {\n        fx.bcx.ins().return_(&[]);", """
    if let Some(ty) = super::aarch64_lane(fx.tcx, &fx.fn_abi.ret) {
        let ret = fx.get_local_place(RETURN_PLACE).to_cvalue(fx);
        let carrier = super::aarch64_lane_send(fx, ty, ret);
        fx.bcx.ins().return_(&[carrier]);
        return;
    }""")
with (root / "mod.rs").open("a") as output:
    output.write("""
// CLIF scalarizes a one-lane integer or pointer vector. For two or four lanes
// narrower than a D register LLVM widens each integer lane independently.
// F64 carries the same bits in a SIMD register or eight-byte stack slot.
fn aarch64_lane<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
) -> Option<Type> {
    let BackendRepr::SimdVector { count, element } = arg.layout.backend_repr else {
        return None;
    };
    use rustc_abi::{Float, Primitive};
    // Darwin normally packs narrow stack arguments. These two short
    // vectors instead occupy D-register slots even after v7. Their
    // payload is contiguous in the low word, with no lane widening.
    let darwin_float = tcx.sess.target.is_like_darwin && matches!(
        (element.primitive(), count.as_u32()),
        (Primitive::Float(Float::F16), 2) | (Primitive::Float(Float::F32), 1)
    );
    if !matches!(arg.mode, PassMode::Direct(_))
        || !(darwin_float || matches!(element.primitive(), Primitive::Int(..) | Primitive::Pointer(_)))
        || !matches!((count.as_u32(), arg.layout.size.bytes()), (1, 1 | 2 | 4 | 8) | (2, 2 | 4) | (4, 4))
        || !crate::rustle_aarch64_fp_abi(tcx.sess)
    {
        return None;
    }
    Some(crate::intrinsics::clif_vector_type(tcx, arg.layout))
}

// For example, u8x2 occupies bits 0..8 and 32..40. The unused bits
// are unspecified on entry, so mask every lane before packing it.
fn aarch64_repack(
    fx: &mut FunctionCx<'_, '_, '_>,
    ty: Type,
    word: Value,
    incoming: bool,
) -> Value {
    if !ty.is_vector() || ty == types::F16X2 {
        return word;
    }
    let packed = ty.lane_bits();
    let widened = 64 / ty.lane_count();
    let (src, dst) = if incoming { (widened, packed) } else { (packed, widened) };
    let mask = fx.bcx.ins().iconst(types::I64, (1i64 << packed) - 1);
    let mut out = fx.bcx.ins().band(word, mask);
    for lane in 1..ty.lane_count() {
        let src_shift = fx.bcx.ins().iconst(types::I64, i64::from(lane * src));
        let shifted = fx.bcx.ins().ushr(word, src_shift);
        let bits = fx.bcx.ins().band(shifted, mask);
        let dst_shift = fx.bcx.ins().iconst(types::I64, i64::from(lane * dst));
        let positioned = fx.bcx.ins().ishl(bits, dst_shift);
        out = fx.bcx.ins().bor(out, positioned);
    }
    out
}

fn aarch64_lane_send<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    ty: Type,
    arg: CValue<'tcx>,
) -> Value {
    let val = arg.load_scalar(fx);
    let bits = if ty.is_vector() || ty.is_float() {
        codegen_bitcast(fx, Type::int(ty.bits() as u16).unwrap(), val)
    } else {
        val
    };
    let word = if ty == types::I64 { bits } else { fx.bcx.ins().uextend(types::I64, bits) };
    let carrier = aarch64_repack(fx, ty, word, false);
    codegen_bitcast(fx, types::F64, carrier)
}

fn aarch64_lane_recv(fx: &mut FunctionCx<'_, '_, '_>, ty: Type, value: Value) -> Value {
    let carrier = codegen_bitcast(fx, types::I64, value);
    if ty == types::I64 {
        return carrier;
    }
    let word = aarch64_repack(fx, ty, carrier, true);
    let bits = fx.bcx.ins().ireduce(Type::int(ty.bits() as u16).unwrap(), word);
    if ty.is_vector() || ty.is_float() { codegen_bitcast(fx, ty, bits) } else { bits }
}
""")
