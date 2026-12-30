"""Lower narrow SIMD lanes in x86-64 signatures, calls and returns."""
from pathlib import Path
import sys

root = Path(sys.argv[1]) / "src/abi"


def before(file, anchor, snippet):
    path = root / (file + ".rs")
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected {file} insertion point {anchor!r}")
    path.write_text(text.replace(anchor, snippet + "\n" + anchor))


before("pass_mode", "        if super::x87_register(self) {\n            return smallvec!", """        if let Some(count) = super::x64_lanes(tcx, self) {
            return (0..count).map(|_| AbiParam::new(types::I32)).collect();
        }""")
before("pass_mode", "        if super::x87_register(self) {\n            return (None,", """        if let Some(count) = super::x64_lanes(tcx, self) {
            return if count == 3 {
                (None, vec![AbiParam::new(types::I32); 3])
            } else {
                (Some(AbiParam::special(types::I64, ArgumentPurpose::StructReturn)), vec![])
            };
        }""")
before("pass_mode", "    assert_assignable(fx, arg.layout().ty, arg_abi.layout.ty, 16);", """    if let Some(count) = super::x64_lanes(fx.tcx, arg_abi) {
        return super::x64_split(fx, arg, count);
    }""")
before("pass_mode", "    let value = match arg_abi.mode {", """    if super::x64_lanes(fx.tcx, arg_abi).is_some() {
        let value = super::x64_pack(fx, arg_abi.layout, &block_params);
        return Some(ArgValue { value, is_underaligned_pointee: false });
    }""")
before("returning", "    let (ret_place, ret_param):", """    if super::x64_lanes(fx.tcx, &fx.fn_abi.ret).is_some_and(|n| n > 3) {
        let ptr = Pointer::new(block_params_iter.next().unwrap());
        return CPlace::for_ptr(ptr, fx.fn_abi.ret.layout);
    }""")
before("returning", "    if super::adapted_register(ret_arg_abi) {", """    if let Some(count) = super::x64_lanes(fx.tcx, ret_arg_abi) {
        let value = if count == 3 {
            let lanes = f(fx, None);
            super::x64_pack(fx, ret_arg_abi.layout, &lanes)
        } else {
            let temp = CPlace::new_stack_slot(fx, ret_arg_abi.layout);
            let ptr = temp.to_ptr().get_addr(fx);
            f(fx, Some(ptr));
            temp.to_cvalue(fx)
        };
        ret_place.write_cvalue(fx, value);
        return;
    }""")
before("returning", "    if super::adapted_register(&fx.fn_abi.ret) {\n        fx.bcx.ins().return_(&[]);", """    if let Some(count) = super::x64_lanes(fx.tcx, &fx.fn_abi.ret) {
        if count == 3 {
            let ret = fx.get_local_place(RETURN_PLACE).to_cvalue(fx);
            let lanes = super::x64_split(fx, ret, count);
            fx.bcx.ins().return_(&lanes);
        } else {
            fx.bcx.ins().return_(&[]);
        }
        return;
    }""")
# A five-to-seven-lane result adds a pointer even under PassMode::Direct.
mod = root / "mod.rs"
source = mod.read_text()
key = "let has_return_arg = matches!(fn_abi.ret.mode, PassMode::Indirect { .. });"
if source.count(key) != 1:
    raise SystemExit("Unexpected variadic return parameter lookup")
mod.write_text(source.replace(key, "let has_return_arg = fn_abi.ret.get_abi_return(fx.tcx).0.is_some();"))
with mod.open("a") as output:
    output.write("\n" + Path(__file__).with_suffix(".rs").read_text())
