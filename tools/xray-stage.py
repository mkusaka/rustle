"""Insert explicit native trace callbacks on x86-64 GNU/Linux MIR paths."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def after(file, anchor, statement):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected native tracing anchor in {file}")
    path.write_text(text.replace(anchor, anchor + "\n" + statement))


after("abi/mod.rs", "    fx.bcx.switch_to_block(start_block);", "    native_trace(fx, 0);")
after("abi/returning.rs", "pub(crate) fn codegen_return(fx: &mut FunctionCx<'_, '_, '_>) {",
      "    super::native_trace(fx, 1);")
# Self tail calls lower to loop jumps, so they do not exit the function.
after("base.rs", "                if !same_instance {", "                    crate::abi::native_trace(fx, 2);")
# A cleanup that propagates an exception bypasses codegen_return. Preserve
# the live exception pointer across the callback, then resume as usual.
after("base.rs", "                    let exception_ptr = fx.bcx.use_var(fx.exception_slot);",
      "                    crate::abi::native_trace(fx, 3);")
with (src / "abi/mod.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("xray.rs").read_text())

# A wide tail transfer bypasses the assembly wrapper's normal return.
# Do not silently leave its entry unmatched.
after("abi/mod.rs", "            let helper = rustle_wide_tail(fx, &sig, &wide, &mut values, addr);",
      """            if fx.tcx.sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.never && !x.skip_exit)
                && !matches!(fx.tcx.codegen_instance_attrs(fx.instance.def).instrument_fn,
                             Some(rustc_attr_ir::InstrumentFnAttr::Off))
            {
                fx.tcx.dcx().span_fatal(source_info.span,
                    "wide ABI tail transfers do not support XRay exit sleds");
            }""")
