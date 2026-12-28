"""Respect padding and component widths when transmuting Rust scalar pairs."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/value_and_place.rs"
src = path.read_text()
old = """                let (data1, data2) = match from.1.backend_repr {
                    BackendRepr::ScalarPair { .. } => {
                        CValue(from.0, dst_layout).load_scalar_pair(fx)
                    }"""
new = """                // Equal aggregate size does not imply identical field widths.
                // Keep compatible pairs in registers. Otherwise use the existing
                // stack path to store the source and read only destination fields.
                let (data1, data2) = match (from.1.backend_repr, dst_layout.backend_repr) {
                    (
                        BackendRepr::ScalarPair { a, b, b_offset },
                        BackendRepr::ScalarPair { a: x, b: y, b_offset: offset },
                    ) if b_offset == offset
                        && a.primitive().size(fx) == x.primitive().size(fx)
                        && b.primitive().size(fx) == y.primitive().size(fx) =>
                    {
                        CValue(from.0, dst_layout).load_scalar_pair(fx)
                    }"""
if src.count(old) != 1:
    raise SystemExit("Unexpected scalar pair assignment, check compiler revision")
path.write_text(src.replace(old, new))
