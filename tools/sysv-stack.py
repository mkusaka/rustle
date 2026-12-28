"""Restore SysV AMD64 stack argument alignment and register availability."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/abi/mod.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift SysV ABI lowering near {old[:64]!r}")
    text = text.replace(old, new)


replace("let params: Vec<_> = return_ptr.into_iter().chain(inputs).collect();",
        """let mut params: Vec<_> = return_ptr.into_iter().chain(inputs).collect();
    rustle_stack_signature(tcx, fn_abi, &mut params);""")
replace("let mut block_params_iter = fx.bcx.func.dfg.block_params(start_block).to_vec().into_iter();",
        """let mut incoming = fx.bcx.func.dfg.block_params(start_block).to_vec();
    for (index, fix) in rustle_stack_fixes(fx.tcx, fx.fn_abi).0 {
        match fix {
            RustleStackFix::Pad(_) => { incoming.remove(index); }
            RustleStackFix::MemoryI128 => {
                incoming[index] = fx.bcx.ins().load(types::I128, MemFlagsData::trusted(), incoming[index], 0);
            }
        }
    }
    let mut block_params_iter = incoming.into_iter();""")
anchor = "        let func_ref = if fn_abi.c_variadic {"
replace(anchor, """        let stack_align = rustle_stack_args(fx, fn_abi, &mut call_args);
        let func_ref = if fn_abi.c_variadic || stack_align > 16 {""")
replace("adjust_call_for_c_variadic(fx, fn_abi, source_info, func_ref, &mut call_args)",
        "adjust_call_for_c_variadic(fx, fn_abi, source_info, func_ref, &mut call_args, stack_align)")
replace("""        call_args: &mut Vec<Value>,
    ) -> CallTarget {
        if fn_abi.conv != CanonAbi::C {""", """        call_args: &mut Vec<Value>,
        stack_align: u64,
    ) -> CallTarget {
        if stack_align > 16 && fx.cgu_name == rustc_span::sym::dummy_cgu_name {
            fx.tcx.dcx().span_fatal(source_info.span, "over-aligned stack arguments require AOT");
        }
        if fn_abi.c_variadic && fn_abi.conv != CanonAbi::C {""")
anchor = "        // Cranelift 0.137 has no variadic call instruction."
replace(anchor, "        rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);\n" + anchor)
replace("""            let name = format!("__rustle_varargs_{:016x}", hash.finish());""",
        """            let name = format!("__rustle_varargs_{:016x}", hash.finish());
            let transfer = rustle_stack_transfer(&name, &operand, xmm, stack, stack_align);""")
replace(r"""                 movl ${xmm}, %eax\n\
                 jmp *{operand}""", "                 {transfer}")
replace("""                } else if ty == types::F32 || ty == types::F64 {
                    if xmm < 8 {
                        xmm += 1;
                    } else {
                        stack += 8;
                    }""", """                } else if ty.is_float() || ty.is_vector() {
                    if xmm < 8 {
                        xmm += 1;
                    } else {
                        let size = u64::from(ty.bytes().max(8));
                        stack = stack.next_multiple_of(size) + size;
                    }""")
source.write_text(text + "\n" + Path(__file__).with_suffix(".rs").read_text())
