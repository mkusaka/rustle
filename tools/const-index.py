"""Read immutable byte tables in place when their addresses cannot escape."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/base.rs"
text = path.read_text()
anchor = """                Rvalue::Use(ref operand, _) => {
                    let val = codegen_operand(fx, operand);
                    lval.write_cvalue(fx, val);"""
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift operand assignment")
path.write_text(text.replace(anchor, """                Rvalue::Use(ref operand, _) => {
                    if let Operand::Constant(c) = operand
                        && matches!(dest_layout.ty.kind(), ty::Array(elem, _) if *elem == fx.tcx.types.u8)
                        && dest_layout.size.bytes() >= 32
                        && rustle_const_index(fx, cur_block, to_place_and_rval.0, c, lval)
                    {
                        return;
                    }
                    let val = codegen_operand(fx, operand);
                    lval.write_cvalue(fx, val);""") + "\n" + Path(__file__).with_suffix(".rs").read_text())
