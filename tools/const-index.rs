// An entry-block assignment dominates the rest of the function. Only replace
// the local's backing storage if every subsequent use is an indexed byte copy.
#[allow(rustc::bad_opt_access)]
fn rustle_const_index<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    block: Block,
    dest: Place<'tcx>,
    constant: &ConstOperand<'tcx>,
    lval: CPlace<'tcx>,
) -> bool {
    use rustc_middle::mir::interpret::{GlobalAlloc, alloc_range};
    use rustc_middle::mir::visit::{MutatingUseContext, NonMutatingUseContext, PlaceContext, Visitor};

    if !dest.projection.is_empty()
        || !matches!(fx.mir.local_kind(dest.local), LocalKind::Temp)
        || block != fx.get_block(START_BLOCK)
        || fx.tcx.sess.opts.optimize == rustc_session::config::OptLevel::No
        || fx.tcx.sess.opts.cg.no_prepopulate_passes
        // Bound repeated scans when a function constructs many tables.
        || fx.mir.basic_blocks.len() > 16
        || fx.mir.local_decls.len() > 64
    {
        return false;
    }

    struct Uses {
        local: Local,
        stored: bool,
        read: bool,
        rejected: bool,
    }
    impl<'tcx> Visitor<'tcx> for Uses {
        fn visit_place(&mut self, place: &Place<'tcx>, context: PlaceContext, location: Location) {
            if place.local != self.local {
                return;
            }
            match (context, place.projection.as_slice()) {
                (PlaceContext::MutatingUse(MutatingUseContext::Store), [])
                    if !self.stored && location.block == START_BLOCK => self.stored = true,
                (PlaceContext::NonMutatingUse(NonMutatingUseContext::Copy), [PlaceElem::Index(_)])
                    if self.stored => self.read = true,
                _ => self.rejected = true,
            }
        }
    }
    let mut uses = Uses { local: dest.local, stored: false, read: false, rejected: false };
    uses.visit_body(fx.mir);
    if uses.rejected || !uses.read {
        return false;
    }

    let (val, ty) = crate::constant::eval_mir_constant(fx, constant);
    let ConstValue::Indirect { alloc_id, offset } = val else { return false };
    let GlobalAlloc::Memory(memory) = fx.tcx.global_alloc(alloc_id) else { return false };
    let alloc = memory.inner();
    if ty != lval.layout().ty
        || offset.bytes() != 0
        || alloc.size() != lval.layout().size
        || alloc.mutability.is_mut()
        || alloc.provenance().ptrs().iter().next().is_some()
        || alloc.init_mask().is_range_initialized(alloc_range(offset, alloc.size())).is_err()
    {
        return false;
    }
    let data = crate::constant::codegen_const_value(fx, val, ty);
    let Some((ptr, None)) = data.try_to_ptr() else { return false };
    fx.local_map[dest.local] = CPlace::for_ptr(ptr, lval.layout());
    true
}
