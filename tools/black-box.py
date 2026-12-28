"""Lower std::hint::black_box and select_unpredictable on Cranelift."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
src = path.read_text()
anchor = "        sym::black_box => {"
if src.count(anchor) != 1 or "Rustle black_box" in src or "sym::select_unpredictable" in src:
    raise SystemExit("Unexpected hint dispatch, check compiler revision")
select = Path(__file__).with_name("select-unpredictable.rs").read_text()
path.write_text(src.replace(anchor, select + Path(__file__).with_suffix(".rs").read_text() + anchor))
