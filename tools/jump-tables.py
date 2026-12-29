"""Honor the switch lowering policy for MIR and inline assembly labels."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(name, before, after):
    path = src / name
    text = path.read_text()
    if text.count(before) != 1:
        raise SystemExit(f"Unexpected switch lowering in {name}")
    path.write_text(text.replace(before, after))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-switch-v1)")
replace("base.rs", "switch.emit(&mut fx.bcx, discr, otherwise_block);",
        "rustle_switch(fx, switch, discr, otherwise_block);")
replace("inline_asm.rs", "switch.emit(&mut fx.bcx, index, first);",
        "crate::base::rustle_switch(fx, switch, index, first);")
with (src / "base.rs").open("a") as f:
    f.write("\n" + Path(__file__).with_suffix(".rs").read_text())
