"""Describe slice and string pointer metadata in Cranelift's DWARF."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/debuginfo/types.rs"
src = path.read_text()


def replace(old, new):
    global src
    if src.count(old) != 1:
        raise SystemExit("Cranelift DWARF type construction changed")
    src = src.replace(old, new)


replace("self.tuple_type(tcx, type_dbg, ty, components)",
        "self.tuple_type(tcx, type_dbg, ty, components, None)")
replace("        components: &'tcx [Ty<'tcx>],",
        "        components: &[Ty<'tcx>],\n        names: Option<[&str; 2]>,")
replace('self.dwarf.strings.add(format!("__{i}"))',
        'self.dwarf.strings.add(names.map_or_else(|| format!("__{i}"), |n| n[i].to_owned()))')
replace("        let pointee_dw_ty = self.debug_type(tcx, type_dbg, pointee_type);", """
        // Use rustc's pointer layout for member offsets, even for a slice
        // of zero-sized elements. The length always counts elements.
        let element = match *pointee_type.kind() {
            ty::Slice(elem) => Some(elem),
            ty::Str => Some(tcx.types.u8),
            _ => None,
        };
        if let Some(elem) = element {
            let mutability = match *ptr_type.kind() {
                ty::RawPtr(_, m) | ty::Ref(_, _, m) => m,
                _ => unreachable!(),
            };
            let data = Ty::new_ptr(tcx, elem, mutability);
            return self.tuple_type(
                tcx, type_dbg, ptr_type, &[data, tcx.types.usize],
                Some(["data_ptr", "length"]),
            );
        }
        let pointee_dw_ty = self.debug_type(tcx, type_dbg, pointee_type);""")
path.write_text(src)
