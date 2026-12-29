// For unoptimized x86-64 full debuginfo, use addressable homes for
// named locals. Other builds keep the backend's usual SSA decisions.
pub(crate) fn debug_homes(fx: &FunctionCx<'_, '_, '_>) -> bool {
    fx.debug_context.is_some()
        && fx.tcx.sess.opts.debuginfo == DebugInfo::Full
        && fx.tcx.sess.opts.optimize == rustc_session::config::OptLevel::No
        && fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
}

pub(crate) fn debug_local(var: &mir::VarDebugInfo<'_>) -> Option<Local> {
    let mir::VarDebugInfoContents::Place(place) = var.value else {
        return None;
    };
    if var.composite.is_some() || !place.projection.is_empty() {
        return None;
    }
    Some(place.local)
}

pub(crate) fn record_debug_homes<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    type_dbg: &mut TypeDebugContext<'tcx>,
) {
    // An uninhabited argument lowers to a trap before the MIR prelude.
    // That function has debug names but no live homes to describe.
    if fx.local_map.is_empty() || !debug_homes(fx) {
        return;
    }
    let Some(function) = fx.func_debug_cx.as_mut() else {
        return;
    };
    let Some(parent) = function.entry_id else {
        return;
    };
    let debug = fx.debug_context.as_mut().unwrap();
    // A name shadowed in inner scopes needs lexical ranges. Do not
    // report a single binding outside its scope as the other one.
    let mut names = FxHashMap::default();
    for var in &fx.mir.var_debug_info {
        *names.entry(var.name).or_insert(0usize) += 1;
    }
    for var in &fx.mir.var_debug_info {
        let Some(local) = debug_local(var) else {
            continue;
        };
        if names[&var.name] != 1 {
            continue;
        }
        let place = fx.local_map[local];
        let Some(pointer) = place.try_to_ptr() else {
            continue;
        };
        let (crate::pointer::PointerBase::Stack(slot), offset) = pointer.debug_base_and_offset()
        else {
            continue;
        };
        let ty = debug.debug_type(fx.tcx, type_dbg, place.layout().ty);
        let (file, line, column) = debug.get_span_loc(fx.tcx, fx.mir.span, var.source_info.span);
        let tag = if var.argument_index.is_some() {
            gimli::DW_TAG_formal_parameter
        } else {
            gimli::DW_TAG_variable
        };
        let id = debug.dwarf.unit.add(parent, tag);
        let die = debug.dwarf.unit.get_mut(id);
        die.set(
            gimli::DW_AT_name,
            AttributeValue::String(var.name.as_str().as_bytes().to_vec()),
        );
        die.set(gimli::DW_AT_type, AttributeValue::UnitRef(ty));
        die.set(
            gimli::DW_AT_decl_file,
            AttributeValue::FileIndex(Some(file)),
        );
        die.set(gimli::DW_AT_decl_line, AttributeValue::Udata(line));
        die.set(gimli::DW_AT_decl_column, AttributeValue::Udata(column));
        function.homes.push((id, slot, i64::from(offset)));
    }
}

impl FunctionDebugContext {
    fn locate_debug_homes(&self, debug: &mut DebugContext, context: &Context) {
        if self.homes.is_empty() {
            return;
        }
        let frame = context
            .compiled_code()
            .unwrap()
            .buffer
            .frame_layout()
            .unwrap();
        for &(entry, slot, offset) in &self.homes {
            // The x86-64 backend preserves RBP. Frame metadata includes
            // outgoing arguments, spills and saved registers, unlike a
            // running sum of source local sizes.
            let disp = i64::from(frame.stackslots[slot].offset)
                - i64::from(frame.frame_to_fp_offset)
                + offset;
            let mut expr = Expression::new();
            expr.op_breg(X86_64::RBP, disp);
            debug
                .dwarf
                .unit
                .get_mut(entry)
                .set(gimli::DW_AT_location, AttributeValue::Exprloc(expr));
        }
    }
}
