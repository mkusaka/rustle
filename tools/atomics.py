"""Support x86-64 Linux 128-bit atomics on Cranelift's cmpxchg16b path."""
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
                && !rustle_has_cx16(fx) && rustle_x64(fx)
            {
                rustle_cmpxchg16b(fx, ptr, test_old, new)
            } else {
                fx.bcx.ins().atomic_cas(MemFlagsData::trusted(), ptr, test_old, new)
            };""")
source.write_text(text + "\n" + Path(__file__).with_suffix(".rs").read_text())
