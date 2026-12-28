"""Recognize pure SIMD view conversions before setting up a full Rust ABI call."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/abi/mod.rs"
source = path.read_text()
anchor = "    let extra_args = &args[fn_sig.inputs().skip_binder().len()..];"
if source.count(anchor) != 1 or "rustle_simd_view" in source:
    raise SystemExit("Unexpected Rust call dispatcher, check compiler revision")
source = source.replace(anchor, """    if !tail && fn_sig.abi() == ExternAbi::Rust
        && ret_place.layout().ty.is_simd()
        && let (Some(callee), Some(dest), [arg]) = (instance, target, args)
        && rustle_simd_view(fx, callee, &arg.node, ret_place)
    {
        let cont = fx.get_block(dest);
        fx.bcx.ins().jump(cont, &[]);
        return;
    }

""" + anchor)
path.write_text(source + "\n" + Path(__file__).with_suffix(".rs").read_text())
