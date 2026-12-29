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

# transmute_unchecked may be well typed even when evaluating it would be
# undefined. Terminate just that MIR path before loading either layout.
base = path.with_name("base.rs")
source = base.read_text()
loop = "    for (bb, bb_data) in fx.mir.basic_blocks.iter_enumerated() {"
stmt = "            codegen_stmt(fx, block, stmt);"
if source.count(loop) != 1 or source.count(stmt) != 1:
    raise SystemExit("Unexpected Cranelift statement lowering")
source = source.replace(loop, "    'blocks: " + loop.lstrip())
base.write_text(source.replace(stmt, """            if let StatementKind::Assign(assignment) = &stmt.kind
                && let Rvalue::Cast(CastKind::Transmute, input, target) = &assignment.1
            {
                let from = fx.layout_of(fx.monomorphize(input.ty(fx.mir, fx.tcx)));
                let to = fx.layout_of(fx.monomorphize(*target));
                if from.size != to.size || from.is_uninhabited() || to.is_uninhabited() {
                    fx.bcx.ins().trap(TrapCode::user(1 /* unreachable */).unwrap());
                    continue 'blocks;
                }
            }
""" + stmt))
