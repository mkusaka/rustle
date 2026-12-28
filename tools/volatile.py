"""Preserve volatile accesses when optimizing a staged Cranelift backend."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
src = path.read_text()
anchor = "        sym::volatile_copy_memory | sym::volatile_copy_nonoverlapping_memory => {"
if src.count(anchor) != 1 or "Rustle volatile" in src:
    raise SystemExit("Unexpected volatile lowering, check compiler revision")
path.write_text(src.replace(anchor, Path(__file__).with_suffix(".rs").read_text() + anchor))
