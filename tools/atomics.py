"""Lower 128-bit atomics on Linux x86-64, RV64, s390x and little-endian AArch64."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
text = source.read_text()
start = "                ty::Uint(UintTy::U128) | ty::Int(IntTy::I128) => {\n                    // FIXME implement 128bit atomics"
cas = "            let old = fx.bcx.ins().atomic_cas(MemFlagsData::trusted(), ptr, test_old, new);"
if text.count(start) != 2 or text.count(cas) != 1:
    raise SystemExit("Unexpected Cranelift atomics lowering")
text = text.replace(start, """                ty::Uint(UintTy::U128) | ty::Int(IntTy::I128)
                    if !rustle_has_cx16(fx) => {""")
text = text.replace(cas, """            let old = if rustle_outline_atomics(fx) {
                rustle_outline_call(fx, intrinsic, generic_args, ptr, Some(test_old), new)
            } else if fx.bcx.func.dfg.value_type(test_old) == types::I128
                && (rustle_s390_atomic(fx) || rustle_arm64_atomic(fx)
                    || rustle_rv64_libatomic(fx) || (!rustle_has_cx16(fx) && rustle_x64(fx)))
            {
                rustle_compare_exchange128(fx, ptr, test_old, new)
            } else {
                fx.bcx.ins().atomic_cas(MemFlagsData::trusted(), ptr, test_old, new)
            };""")
load = "        sym::atomic_load => {"
if text.count(load) != 1:
    raise SystemExit("Unexpected Cranelift atomic load lowering")
text = text.replace(load, """        // The big-endian ABI carries at most a 64-bit integer here.
        // Never transfer a u128 through the little-endian helper convention.
        sym::atomic_load | sym::atomic_store | sym::atomic_cxchg | sym::atomic_cxchgweak
        | sym::atomic_xchg | sym::atomic_xadd | sym::atomic_xsub
        | sym::atomic_and | sym::atomic_or | sym::atomic_xor | sym::atomic_nand
        | sym::atomic_min | sym::atomic_max | sym::atomic_umin | sym::atomic_umax
            if matches!(generic_args.type_at(0).kind(), ty::Uint(UintTy::U128) | ty::Int(IntTy::I128))
                && crate::rustle_be8(fx.tcx.sess) =>
        {
            fx.tcx.dcx().span_fatal(source_info.span, "big-endian AArch64 atomics require at most 64 bits");
        }
        sym::atomic_load | sym::atomic_store
        | sym::atomic_xchg | sym::atomic_xadd | sym::atomic_xsub
        | sym::atomic_and | sym::atomic_or | sym::atomic_xor | sym::atomic_nand
        | sym::atomic_min | sym::atomic_max | sym::atomic_umin | sym::atomic_umax
            if matches!(generic_args.type_at(0).kind(), ty::Uint(UintTy::U128) | ty::Int(IntTy::I128))
                && (rustle_s390_atomic(fx) || rustle_arm64_atomic(fx)
                    || rustle_rv64_libatomic(fx) || (rustle_x64(fx) && !rustle_has_cx16(fx)
                    && (rustle_local_cx16(fx) || rustle_libatomic(fx)))) =>
        {
            rustle_local_atomic128(fx, intrinsic, args, ret);
        }
""" + load)
# CLIF has no x64 i128 RMW lowering without CX16. Catch all eleven
# operations before instruction selection, including signed and unsigned min/max.
rmw = "        sym::atomic_xchg => {"
if text.count(rmw) != 1 or text.count(".atomic_rmw(") != 11:
    raise SystemExit("Unexpected Cranelift atomic RMW lowering")
text = text.replace(rmw, """        sym::atomic_xchg | sym::atomic_xadd | sym::atomic_xsub
        | sym::atomic_and | sym::atomic_or | sym::atomic_xor | sym::atomic_nand
        | sym::atomic_min | sym::atomic_max | sym::atomic_umin | sym::atomic_umax
            if matches!(generic_args.type_at(0).kind(), ty::Uint(UintTy::U128) | ty::Int(IntTy::I128))
                && rustle_x64(fx) && !rustle_has_cx16(fx) =>
        {
            fx.tcx.dcx().span_fatal(
                source_info.span,
                "128-bit atomic read-modify-write requires -Ctarget-feature=+cmpxchg16b on this backend or -latomic on x86-64 GNU/Linux",
            );
        }
""" + rmw)
for op, operand in (("Xchg", "new"), ("Add", "amount"), ("Sub", "amount"),
                    ("And", "src"), ("Or", "src"), ("Xor", "src")):
    plain = f"fx.bcx.ins().atomic_rmw(ty, MemFlagsData::trusted(), AtomicRmwOp::{op}, ptr, {operand})"
    if text.count(plain) != 1:
        raise SystemExit(f"Unexpected Cranelift atomic {op} lowering")
    text = text.replace(plain, f"""if rustle_outline_atomics(fx) {{
                    rustle_outline_call(fx, intrinsic, generic_args, ptr, None, {operand})
                }} else {{
                    {plain}
                }}""")
source.write_text(text + "\n" + Path(__file__).with_suffix(".rs").read_text())
