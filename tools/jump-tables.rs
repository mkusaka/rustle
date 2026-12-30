// Cranelift's Switch can emit br_table even for two consecutive keys.
// Its I128 table offset also sign-extends a u64 base above i64::MAX.
// Keep full-width switches on direct comparisons even in default mode.
pub(crate) fn rustle_switch(
    fx: &mut FunctionCx<'_, '_, '_>,
    switch: cranelift_frontend::Switch,
    value: Value,
    fallback: Block,
) {
    // A CLIF br_table can jump to internal blocks without an ENDBR64.
    if fx.tcx.sess.opts.cg.jump_tables
        && !crate::rustle_ibt(fx.tcx.sess)
        && !crate::rustle_be8(fx.tcx.sess)
        && fx.bcx.func.dfg.value_type(value) != types::I128
    {
        switch.emit(&mut fx.bcx, value, fallback);
        return;
    }

    // MIR keys are unsigned bit patterns, including signed discriminants.
    // Use full-width constants so high u128 keys never alias smaller ones.
    fn tree(b: &mut FunctionBuilder<'_>, value: Value, cases: &[(u128, Block)], fallback: Block) {
        if cases.is_empty() {
            b.ins().jump(fallback, &[]);
            return;
        }
        let mid = cases.len() / 2;
        let (key, dest) = cases[mid];
        let ty = b.func.dfg.value_type(value);
        let bound = if ty == types::I128 {
            let lo = b.ins().iconst(types::I64, key as i64);
            let hi = b.ins().iconst(types::I64, (key >> 64) as i64);
            b.ins().iconcat(lo, hi)
        } else {
            b.ins().iconst(ty, key as i64)
        };
        if cases.len() == 1 {
            let hit = b.ins().icmp(IntCC::Equal, value, bound);
            b.ins().brif(hit, dest, &[], fallback, &[]);
            return;
        }
        let lower = b.create_block();
        let upper = b.create_block();
        let below = b.ins().icmp(IntCC::UnsignedLessThan, value, bound);
        b.ins().brif(below, lower, &[], upper, &[]);
        b.seal_block(lower);
        b.seal_block(upper);
        b.switch_to_block(lower);
        tree(b, value, &cases[..mid], fallback);
        b.switch_to_block(upper);
        tree(b, value, &cases[mid..], fallback);
    }

    let mut cases: Vec<_> = switch.entries().iter().map(|(&k, &v)| (k, v)).collect();
    cases.sort_unstable_by_key(|&(k, _)| k);
    tree(&mut fx.bcx, value, &cases, fallback);
}
