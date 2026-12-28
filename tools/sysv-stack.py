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
    for (index, fix) in rustle_stack_fixes(fx.tcx, fx.fn_abi) {
        match fix {
            RustleStackFix::Pad => { incoming.remove(index); }
            RustleStackFix::MemoryI128 => {
                incoming[index] = fx.bcx.ins().load(types::I128, MemFlagsData::trusted(), incoming[index], 0);
            }
        }
    }
    let mut block_params_iter = incoming.into_iter();""")
anchor = "        let func_ref = if fn_abi.c_variadic {"
replace(anchor, "        rustle_stack_args(fx, fn_abi, &mut call_args);\n" + anchor)
anchor = "        // Cranelift 0.137 has no variadic call instruction."
replace(anchor, "        rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);\n" + anchor)
source.write_text(text + "\n" + Path(__file__).with_suffix(".rs").read_text())
