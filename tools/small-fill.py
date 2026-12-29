"""Lower short byte array repeats and nonvolatile write_bytes without libc."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
base = src / "base.rs"
intrinsics = src / "intrinsics/mod.rs"
repeat = """                        let times = fx.bcx.ins().iconst(fx.pointer_type, times as i64);
                        // FIXME use emit_small_memset where possible
                        let addr = lval.to_ptr().get_addr(fx);
                        let val = operand.load_scalar(fx);
                        fx.bcx.call_memset(fx.target_config, addr, val, times);"""
write = """            // FIXME make the memset actually volatile when switching to emit_small_memset
            // FIXME use emit_small_memset
            fx.bcx.call_memset(fx.target_config, dst_ptr, val, count);"""
body = base.read_text()
dispatch = intrinsics.read_text()
if body.count(repeat) != 1 or dispatch.count(write) != 1:
    raise SystemExit("Unexpected Cranelift byte fill lowering")

base.write_text(body.replace(repeat, """                        let addr = lval.to_ptr().get_addr(fx);
                        let val = operand.load_scalar(fx);
                        if !rustle_small_fill(fx, addr, val, times) {
                            let times = fx.bcx.ins().iconst(fx.pointer_type, times as i64);
                            fx.bcx.call_memset(fx.target_config, addr, val, times);
                        }""") + "\n" + Path(__file__).with_suffix(".rs").read_text())

# Keep the runtime byte count and existing fallback for all other cases.
intrinsics.write_text(dispatch.replace(write, """            let inlined = intrinsic == sym::write_bytes
                && args[2].node.constant()
                    .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_target_usize(fx.tcx))
                    .and_then(|n| n.checked_mul(pointee_size))
                    .is_some_and(|bytes| crate::base::rustle_small_fill(fx, dst_ptr, val, bytes));
            if !inlined {
                fx.bcx.call_memset(fx.target_config, dst_ptr, val, count);
            }"""))
