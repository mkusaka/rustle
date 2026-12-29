"""Lower literal shifts and power-of-two division on native x64 limbs."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/base.rs"
src = path.read_text()
anchor = "                    let res = if let Some(bin_op) = bin_op.overflowing_to_wrapping() {"
if src.count(anchor) != 1:
    raise SystemExit("Unexpected MIR integer operation dispatcher")
path.write_text(src.replace(anchor, """                    let res = if matches!(bin_op,
                        BinOp::Div | BinOp::Rem | BinOp::Shl | BinOp::Shr |
                        BinOp::ShlUnchecked | BinOp::ShrUnchecked)
                        && let Some(value) = rustle_wide_constant(fx, bin_op, lhs, &lhs_rhs.1)
                    {
                        value
                    } else if let Some(bin_op) = bin_op.overflowing_to_wrapping() {""")
                + "\n" + Path(__file__).with_suffix(".rs").read_text())
