"""Describe wide pointers and source-level records in Cranelift DWARF."""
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
# The fallback [u8; size] is shared by unrelated types. Give each record
# its own DIE before attaching its definition and member source locations.
replace("    type_map: FxHashMap<Ty<'tcx>, UnitEntryId>,", """
    type_map: FxHashMap<Ty<'tcx>, UnitEntryId>,
    active_records: Vec<ty::AdtDef<'tcx>>,""")
replace("            // ty::Adt(def, ..)", """
            ty::Adt(def, _) if def.is_enum()
                && rustc_codegen_ssa::debuginfo::wants_c_like_enum_debuginfo(
                    tcx, FullyMonomorphizedLayoutCx(tcx).layout_of(ty),
                ) =>
            {
                let layout = FullyMonomorphizedLayoutCx(tcx).layout_of(ty);
                let base = rustc_codegen_ssa::debuginfo::tag_base_type(tcx, layout);
                let base_id = self.debug_type(tcx, type_dbg, base);
                let name = type_names::compute_debuginfo_type_name(tcx, ty, false);
                let id = self.dwarf.unit.add(self.dwarf.unit.root(), gimli::DW_TAG_enumeration_type);
                let entry = self.dwarf.unit.get_mut(id);
                entry.set(gimli::DW_AT_name, AttributeValue::StringRef(self.dwarf.strings.add(name)));
                entry.set(gimli::DW_AT_type, AttributeValue::UnitRef(base_id));
                entry.set(gimli::DW_AT_byte_size, AttributeValue::Udata(layout.size.bytes()));
                entry.set(gimli::DW_AT_alignment, AttributeValue::Udata(layout.align.bytes()));
                let locations = tcx.sess.opts.unstable_opts.debug_info_type_line_numbers;
                if locations {
                    self.record_location(tcx, id, tcx.def_span(def.did()));
                }
                for (index, discr) in def.discriminants(tcx) {
                    let variant = def.variant(index);
                    // The logical type of a Rust discriminant can be wider
                    // than its actual tag. Use the tag's width and sign.
                    let value = if layout.size.bits() == 128 && self.dwarf.unit.encoding().version >= 5 {
                        AttributeValue::Data16(discr.val)
                    } else if layout.size.bits() == 128 {
                        let bytes = match self.endian {
                            gimli::RunTimeEndian::Little => discr.val.to_le_bytes(),
                            gimli::RunTimeEndian::Big => discr.val.to_be_bytes(),
                        };
                        AttributeValue::Block(bytes.to_vec())
                    } else if matches!(base.kind(), ty::Int(_)) {
                        AttributeValue::Sdata(layout.size.sign_extend(discr.val) as i64)
                    } else {
                        AttributeValue::Udata(layout.size.truncate(discr.val) as u64)
                    };
                    let item = self.dwarf.unit.add(id, gimli::DW_TAG_enumerator);
                    let name = self.dwarf.strings.add(variant.name.to_string());
                    let entry = self.dwarf.unit.get_mut(item);
                    entry.set(gimli::DW_AT_name, AttributeValue::StringRef(name));
                    entry.set(gimli::DW_AT_const_value, value);
                    if locations {
                        self.record_location(tcx, item, tcx.def_span(variant.def_id));
                    }
                }
                id
            }
            ty::Adt(def, _)
                if tcx.sess.opts.unstable_opts.debug_info_type_line_numbers
                    && (def.is_struct() || def.is_union())
                    && !def.repr().simd() && !def.repr().scalable()
                    && type_dbg.active_records.iter().filter(|&d| d == def).count() < 8 =>
            {
                let cx = FullyMonomorphizedLayoutCx(tcx);
                let layout = cx.layout_of(ty);
                let tag = if def.is_union() {
                    gimli::DW_TAG_union_type
                } else {
                    gimli::DW_TAG_structure_type
                };
                let id = self.dwarf.unit.add(self.dwarf.unit.root(), tag);
                let name = type_names::compute_debuginfo_type_name(tcx, ty, false);
                let entry = self.dwarf.unit.get_mut(id);
                entry.set(gimli::DW_AT_name, AttributeValue::StringRef(self.dwarf.strings.add(name)));
                if layout.is_sized() {
                    entry.set(gimli::DW_AT_byte_size, AttributeValue::Udata(layout.size.bytes()));
                    entry.set(gimli::DW_AT_alignment, AttributeValue::Udata(layout.align.bytes()));
                }
                self.record_location(tcx, id, tcx.def_span(def.did()));

                // Self-pointers reuse this DIE. Guard generic cycles that
                // instantiate a different type at every recursive step.
                type_dbg.type_map.insert(ty, id);
                type_dbg.active_records.push(*def);
                for (i, field) in def.non_enum_variant().fields.iter().enumerate() {
                    let field_ty = layout.field(&cx, i).ty;
                    let dw_ty = self.debug_type(tcx, type_dbg, field_ty);
                    let member = self.dwarf.unit.add(id, gimli::DW_TAG_member);
                    let name = if field.name.as_str().parse::<usize>().is_ok() {
                        format!("__{i}")
                    } else {
                        field.name.to_string()
                    };
                    let entry = self.dwarf.unit.get_mut(member);
                    entry.set(gimli::DW_AT_name, AttributeValue::StringRef(self.dwarf.strings.add(name)));
                    entry.set(gimli::DW_AT_type, AttributeValue::UnitRef(dw_ty));
                    entry.set(
                        gimli::DW_AT_data_member_location,
                        AttributeValue::Udata(layout.fields.offset(i).bytes()),
                    );
                    self.record_location(tcx, member, tcx.def_span(field.did));
                }
                let _ = type_dbg.active_records.pop();
                id
            }""")
replace("    fn placeholder_for_type<'tcx>(", """
    fn record_location(&mut self, tcx: TyCtxt<'_>, id: UnitEntryId, span: rustc_span::Span) {
        if span.is_dummy() {
            return;
        }
        let (file, line, column) = self.get_span_loc(tcx, rustc_span::DUMMY_SP, span);
        let entry = self.dwarf.unit.get_mut(id);
        entry.set(gimli::DW_AT_decl_file, AttributeValue::FileIndex(Some(file)));
        entry.set(gimli::DW_AT_decl_line, AttributeValue::Udata(line));
        entry.set(gimli::DW_AT_decl_column, AttributeValue::Udata(column));
    }

    fn placeholder_for_type<'tcx>(""")
path.write_text(src)
