"""Lower 128-bit atomics on Linux x86-64 and little-endian AArch64."""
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
text = text.replace(cas, """            let old = if fx.bcx.func.dfg.value_type(test_old) == types::I128
                && (rustle_arm64_atomic(fx) || (!rustle_has_cx16(fx) && rustle_x64(fx)))
            {
                rustle_compare_exchange128(fx, ptr, test_old, new)
            } else {
                fx.bcx.ins().atomic_cas(MemFlagsData::trusted(), ptr, test_old, new)
            };""")
load = "        sym::atomic_load => {"
if text.count(load) != 1:
    raise SystemExit("Unexpected Cranelift atomic load lowering")
text = text.replace(load, """        sym::atomic_load | sym::atomic_store
        | sym::atomic_xchg | sym::atomic_xadd | sym::atomic_xsub
        | sym::atomic_and | sym::atomic_or | sym::atomic_xor | sym::atomic_nand
        | sym::atomic_min | sym::atomic_max | sym::atomic_umin | sym::atomic_umax
            if matches!(generic_args.type_at(0).kind(), ty::Uint(UintTy::U128) | ty::Int(IntTy::I128))
                && (rustle_arm64_atomic(fx) || (rustle_x64(fx) && !rustle_has_cx16(fx)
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
# The Ohm compiler pins Cranelift 0.135 and keeps the Linux helper.
pair = "false" if "--ohm-1.100.0-18" in sys.argv[2:] else "true"
source.write_text(text + f"\nconst RUSTLE_PAIR_CAS: bool = {pair};\n" + Path(__file__).with_suffix(".rs").read_text())
