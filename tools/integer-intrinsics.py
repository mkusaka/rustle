"""Inline common integer intrinsics while retaining rustc's forced fallback mode."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
src = path.read_text()
anchor = "        sym::rotate_left => {"
if src.count(anchor) != 1 or "sym::unchecked_funnel_shl" in src or "sym::carrying_mul_add" in src:
    raise SystemExit("Unexpected integer intrinsic dispatch, check compiler revision")
path.write_text(src.replace(anchor, Path(__file__).with_suffix(".rs").read_text() + anchor))

wide = path.parent.parent / "codegen_i128.rs"
src = wide.read_text()
anchor = "    let oflow_out_place = CPlace::new_stack_slot(fx, fx.layout_of(fx.tcx.types.i32));"
if src.count(anchor) != 1:
    raise SystemExit("Unexpected checked i128 multiplication, check compiler revision")
src = src.replace(anchor, """    if rustle_wide_elf(fx) {
        let a = lhs.load_scalar(fx);
        let b = rhs.load_scalar(fx);
        let zero = fx.bcx.ins().iconst(types::I64, 0);
        let addend = fx.bcx.ins().iconcat(zero, zero);
        let (low, high) = rustle_wide_mul_add(fx, a, b, addend, addend, is_signed);
        // The full product fits iff its upper half is exactly the sign
        // extension (unsigned: zero extension) of the lower half.
        let expected = if is_signed {
            let (_, top) = fx.bcx.ins().isplit(low);
            let sign = fx.bcx.ins().sshr_imm_u(top, 63);
            fx.bcx.ins().iconcat(sign, sign)
        } else {
            addend
        };
        let overflow = fx.bcx.ins().icmp(IntCC::NotEqual, high, expected);
        let layout = fx.layout_of(Ty::new_tup(fx.tcx, &[lhs.layout().ty, fx.tcx.types.bool]));
        return Some(CValue::by_val_pair(low, overflow, layout));
    }
""" + anchor)
anchor = "            let args = [lhs.load_scalar(fx), rhs.load_scalar(fx)];"
if src.count(anchor) != 1:
    raise SystemExit("Unexpected i128 division, check compiler revision")
src = src.replace(anchor, anchor + """
            if let Some(value) = rustle_div_power(fx, bin_op, is_signed, args) {
                return Some(CValue::by_val(value, lhs.layout()));
            }""")
wide.write_text(src + Path(__file__).with_name("wide-mul.rs").read_text()
                + Path(__file__).with_name("wide-div.rs").read_text())
