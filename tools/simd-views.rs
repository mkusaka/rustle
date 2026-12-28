// Fold only private, monomorphic core integer SIMD views whose MIR
// is exactly RETURN_PLACE = transmute(arg1); return. This never
// moves a call, a target-specific operation or a branch across ABIs.
fn rustle_simd_view<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    callee: ty::Instance<'tcx>,
    arg: &mir::Operand<'tcx>,
    ret_place: CPlace<'tcx>,
) -> bool {
    if matches!(ret_place.layout().size.bytes(), 16 | 32 | 64)
        && let InstanceKind::Item(id) = callee.def
        && callee.args.is_empty()
        && !id.is_local()
        && fx.tcx.lang_items().sized_trait().map(|d| d.krate) == Some(id.krate)
        && !fx.tcx.visibility(id).is_public()
        && let Some(dst) = ret_place.try_to_ptr()
    {
        let sess = fx.tcx.sess;
        let opts = &sess.opts.unstable_opts;
        let cg = &sess.opts.cg;
        let attrs = fx.tcx.codegen_fn_attrs(id);
        if sess.target.arch == Arch::X86_64
            && sess.target.os == rustc_target::spec::Os::Linux
            && fx.pointer_type == types::I64
            && matches!(
                sess.opts.optimize,
                rustc_session::config::OptLevel::More | rustc_session::config::OptLevel::Aggressive
            )
            && opts.inline_mir != Some(false)
            && !cg.no_prepopulate_passes
            && !cg.profile_generate.enabled()
            && cg.profile_use.is_none()
            && cg.profile_sample_use.is_none()
            && !sess.instrument_coverage()
            && sess.sanitizers().is_empty()
            && sess.stack_protector() == rustc_target::spec::StackProtector::None
            && matches!(
                opts.instrument_mcount,
                rustc_session::config::InstrumentMcount::Disabled
            )
            && opts.instrument_xray.is_none()
            && opts.patchable_function_entry == Default::default()
            && matches!(
                opts.cf_protection,
                rustc_session::config::CFProtection::None
            )
            && attrs.flags.is_empty()
            && attrs.target_features.is_empty()
            && matches!(attrs.inline, rustc_attr_ir::InlineAttr::Hint)
            && matches!(attrs.optimize, rustc_attr_ir::OptimizeAttr::Default)
            && attrs.symbol_name.is_none()
            && attrs.foreign_item_symbol_aliases.is_empty()
            && attrs.linkage.is_none()
            && attrs.import_linkage.is_none()
            && attrs.link_section.is_none()
            && attrs.instruction_set.is_none()
            && attrs.instrument_fn.is_none()
            && attrs.patchable_function_entry.is_none()
            && fx.tcx.is_mir_available(id)
        {
            let body = fx.tcx.instance_mir(callee.def);
            let bb = &body.basic_blocks[mir::START_BLOCK];
            let src_ty = fx.monomorphize(arg.ty(fx.mir, fx.tcx));
            let packed = |ty: Ty<'tcx>| {
                if !ty.is_simd() {
                    return false;
                }
                let (n, elem) = ty.simd_size_and_type(fx.tcx);
                let bits = match elem.kind() {
                    ty::Int(i) => i.bit_width(),
                    ty::Uint(i) => i.bit_width(),
                    _ => None,
                };
                bits.is_some_and(|b| n * b == ret_place.layout().size.bits())
            };
            if body.arg_count == 1
                && body.basic_blocks.len() == 1
                && body.local_decls.len() == 2
                && matches!(bb.terminator().kind, mir::TerminatorKind::Return)
                && let [stmt] = bb.statements.as_slice()
                && let mir::StatementKind::Assign(assign) = &stmt.kind
                && assign.0.as_local() == Some(mir::RETURN_PLACE)
                && let mir::Rvalue::Cast(mir::CastKind::Transmute, op, target_ty) = &assign.1
                && let Some(local) = op.place().and_then(|p| p.as_local())
                && local.index() == 1
                && body.local_decls[local].ty == src_ty
                && body.return_ty() == ret_place.layout().ty
                && *target_ty == ret_place.layout().ty
                && packed(src_ty)
                && packed(*target_ty)
                && fx.layout_of(src_ty).size == ret_place.layout().size
            {
                let src = codegen_operand(fx, arg).force_stack(fx).0;
                // Unaligned loads, all before any potentially overlapping stores.
                let chunks: SmallVec<[(i64, Value); 4]> = (0..ret_place.layout().size.bytes())
                    .step_by(16)
                    .map(|offset| {
                        let off = offset.cast_signed();
                        (
                            off,
                            src.offset_i64(fx, off)
                                .load(fx, types::I8X16, MemFlagsData::new()),
                        )
                    })
                    .collect();
                for (off, value) in chunks {
                    dst.offset_i64(fx, off)
                        .store(fx, value, MemFlagsData::new());
                }
                return true;
            }
        }
    }
    false
}
