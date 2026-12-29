"""Bound the allocation made by GVN for a synthetic uninitialized value."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "rustc_mir_transform/src/gvn.rs"
source = path.read_text()
anchor = "    if !op.is_immediate_uninit()\n        && !matches!("
if source.count(anchor) != 1:
    raise SystemExit("Unexpected GVN constant propagation guard")
start = source.index("    // But we *do* want to synthesize any size constant")
end = source.index(anchor, start)
path.write_text(source[:start] + """    // Small uninitialized values benefit from special codegen handling.
    // Materializing an immediate as an allocation reserves its entire
    // layout in the compiler. Keep larger values as MIR operations.
    if op.is_immediate_uninit() && op.layout.size.bytes() > (1 << 20) {
        return None;
    }
""" + source[end:])
