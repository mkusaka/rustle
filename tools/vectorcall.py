"""Adapt vectorcall and wide Win64 SIMD on x86-64 Linux."""
from pathlib import Path
import sys

root = Path(sys.argv[1]) / "src"
path = root / "abi/mod.rs"
src = path.read_text()


def after(anchor, statement):
    global src
    if src.count(anchor) != 1:
        raise SystemExit(f"Unexpected vectorcall insertion point {anchor!r}")
    src = src.replace(anchor, anchor + "\n" + statement)


after("rustle_stack_signature(tcx, fn_abi, &mut params);", """    if let Some(map) = vectorcall(tcx, fn_abi) {
        params = map.signature;
    }""")
after("let mut incoming = fx.bcx.func.dfg.block_params(start_block).to_vec();", """    if let Some(map) = vectorcall(fx.tcx, fx.fn_abi) {
        incoming = map.incoming(fx, &incoming);
    }""")
after("let (stack_align, wide) = rustle_stack_args(fx, fn_abi, &mut call_args);", """        if let Some(map) = vectorcall(fx.tcx, fn_abi) {
            call_args = map.outgoing(fx, &call_args);
        }""")
after("X86Call::SysV64 => CallConv::SystemV,", """            X86Call::Vectorcall => if sess.target.is_like_windows {
                CallConv::WindowsFastcall
            } else {
                CallConv::SystemV
            },""")
after("let mut plan = WideAbi::default();", """    if let Some(map) = vectorcall(tcx, abi) {
        return (Vec::new(), 16, map.plan);
    }""")
after("rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);", """        if let Some(map) = vectorcall(fx.tcx, fn_abi) {
            abi_params = map.signature;
            if fx.tcx.sess.target.is_like_windows && wide.needed() {
                return win64_vector_call(fx, target, sig_ref, abi_params, call_args, wide, fn_abi.c_variadic);
            }
        }""")
anchor = "let ptr = fx.bcx.ins().load(types::I64, MemFlagsData::trusted(), slot, 0);"
if src.count(anchor) != 1:
    raise SystemExit("unexpected wide incoming pointer")
src = src.replace(anchor, """let ptr = if fx.tcx.sess.target.is_like_windows || fx.fn_abi.conv == CanonAbi::X86(X86Call::Win64) {
            slot
        } else {
            fx.bcx.ins().load(types::I64, MemFlagsData::trusted(), slot, 0)
        };""")
anchor = """let ptr = call_args.remove(0);
            let slot = fx.create_stack_slot(8, 8);
            slot.store(fx, ptr, MemFlagsData::trusted());
            call_args.push(slot.get_addr(fx));"""
if src.count(anchor) != 1:
    raise SystemExit("unexpected wide outgoing pointer")
src = src.replace(anchor, """let ptr = call_args.remove(0);
            if fx.tcx.sess.target.is_like_windows || fn_abi.conv == CanonAbi::X86(X86Call::Win64) {
                call_args.push(ptr);
            } else {
                let slot = fx.create_stack_slot(8, 8);
                slot.store(fx, ptr, MemFlagsData::trusted());
                call_args.push(slot.get_addr(fx));
            }""")
src = src.replace("incoming.remove(fixed_count - 1)", """incoming.remove(
            if fx.tcx.sess.target.is_like_windows || matches!(fx.fn_abi.conv, CanonAbi::X86(X86Call::Vectorcall | X86Call::Win64)) {
                incoming.len() - 1 - usize::from(fx.tcx.sess.target.is_like_windows && fx.fn_abi.c_variadic)
            } else {
                fixed_count - 1
            },
        )""")
src = src.replace("let symbol = tcx.symbol_name(instance).name;",
                  "let symbol = vectorcall_symbol(tcx, instance).name;")
src = src.replace("tcx.symbol_name(inst).name", "vectorcall_symbol(tcx, inst).name")
path.write_text(src + "\n" + Path(__file__).with_suffix(".rs").read_text())

# Keep imports, definitions, section mapping, and assembly references consistent.
for name in ("driver/mod.rs", "driver/aot.rs", "base.rs", "inline_asm.rs", "global_asm.rs"):
    path = root / name
    src = path.read_text()
    key = "tcx.symbol_name(instance)"
    if key not in src:
        raise SystemExit(f"Missing symbol lookup in {name}")
    for prefix in ("fx.", "self.", ""):
        src = src.replace(prefix + key, f"crate::abi::vectorcall_symbol({prefix}tcx, instance)")
    path.write_text(src)

# Foreign statics can use verbatim names too, including pointer operands
# of inline and global assembly. Keep ordinary Rust mangling unchanged.
for name, prefix, arg in (
    ("constant.rs", "", "instance"),
    ("debuginfo/mod.rs", "", "Instance::mono(tcx, def_id)"),
    ("inline_asm.rs", "fx.", "Instance::mono(fx.tcx, def_id)"),
    ("global_asm.rs", "", "Instance::mono(tcx, def_id)"),
):
    path = root / name
    src = path.read_text()
    key = f"{prefix}tcx.symbol_name({arg}).name"
    if src.count(key) != 1:
        raise SystemExit(f"Unexpected static symbol lookup in {name}")
    path.write_text(src.replace(key, f"crate::abi::vectorcall_symbol({prefix}tcx, {arg}).name"))
