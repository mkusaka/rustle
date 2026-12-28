"""Inline common integer intrinsics while retaining rustc's forced fallback mode."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
src = path.read_text()
anchor = "        sym::rotate_left => {"
if src.count(anchor) != 1 or "sym::unchecked_funnel_shl" in src or "sym::carrying_mul_add" in src:
    raise SystemExit("Unexpected integer intrinsic dispatch, check compiler revision")
path.write_text(src.replace(anchor, Path(__file__).with_suffix(".rs").read_text() + anchor))
