// One independent profile per CGU. Never share a training file between
// successive compilations in a resident compiler process.
#[derive(Default)]
pub(crate) struct NativeProfile {
    cold: std::collections::HashSet<(u64, u64)>,
    report: Option<ProfileReport>,
}

// Each CGU lowers its own functions sequentially. Count local instances
// only, so shared dependency code cannot hide a stale application profile.
#[derive(Default)]
struct ProfileReport {
    trained: std::collections::HashMap<u64, u64>,
    local: std::cell::Cell<usize>,
    matched: std::cell::Cell<usize>,
    cold_blocks: std::cell::Cell<usize>,
}

impl NativeProfile {
    pub(crate) fn load(tcx: TyCtxt<'_>, module: &mut dyn Module) -> Self {
        use rustc_session::config::SwitchWithOptPath;

        // Each linked CGU contributes its requested output directory once.
        // Keep the training records independent of this runtime setting.
        if let SwitchWithOptPath::Enabled(Some(dir)) = &tcx.sess.opts.cg.profile_generate {
            if dir.as_os_str().is_empty() {
                tcx.dcx().fatal("Expected a nonempty Rustle profile directory");
            }
            let mut bytes = dir.as_os_str().as_encoded_bytes().to_vec();
            bytes.push(0);
            let mut data = cranelift_module::DataDescription::new();
            data.set_custom_section("rustle_pgo_dir");
            data.set_align(1);
            data.set_used(true);
            data.define(bytes.into_boxed_slice());
            let id = module.declare_anonymous_data(false, false).unwrap();
            module.define_data(id, &data).unwrap();
        }
        let Some(path) = &tcx.sess.opts.cg.profile_use else {
            return Self::default();
        };
        let data = std::fs::read(path)
            .unwrap_or_else(|e| tcx.dcx().fatal(format!("Cannot read Rustle profile: {e}")));
        let Some(entries) = data.strip_prefix(b"RUSTPGO1") else {
            tcx.dcx().fatal("Expected a native RUSTPGO1 profile");
        };
        if entries.is_empty() || entries.len() % 24 != 0 {
            tcx.dcx().fatal("Malformed Rustle profile");
        }
        let mut values = std::collections::HashMap::new();
        let mut peak = std::collections::HashMap::new();
        for entry in entries.chunks_exact(24) {
            let word = |i| u64::from_le_bytes(entry[i..i + 8].try_into().unwrap());
            let (key, block, count) = (word(0), word(8), word(16));
            if values.insert((key, block), count).is_some() {
                tcx.dcx().fatal("Duplicate Rustle profile record");
            }
            let max = peak.entry(key).or_insert(0);
            *max = (*max).max(count);
        }
        let cold = values
            .into_iter()
            .filter_map(|((key, bb), hits)| {
                (bb != 0 && peak[&key] >= 100 && hits.saturating_mul(100) < peak[&key])
                    .then_some((key, bb))
            })
            .collect();
        let report = (std::env::var("RUSTLE_PGO_REPORT").as_deref() == Ok("1")).then(|| {
            ProfileReport {
                trained: peak,
                ..Default::default()
            }
        });
        Self { cold, report }
    }

    pub(crate) fn emit_report(&self) {
        if let Some(report) = &self.report
            && report.local.get() > 0
        {
            eprintln!(
                "rustle-pgo: local={} matched={} cold_blocks={}",
                report.local.get(),
                report.matched.get(),
                report.cold_blocks.get()
            );
        }
    }
}

fn profile_key(fx: &FunctionCx<'_, '_, '_>) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::hash::DefaultHasher::new();
    // Cargo changes crate disambiguators when training flags change.
    fx.tcx
        .crate_name(fx.instance.def_id().krate)
        .as_str()
        .hash(&mut h);
    rustc_middle::ty::print::with_no_trimmed_paths!(fx.instance.to_string()).hash(&mut h);
    for bb in fx.mir.basic_blocks.iter() {
        bb.statements.len().hash(&mut h);
        std::mem::discriminant(&bb.terminator().kind).hash(&mut h);
        for succ in bb.terminator().successors() {
            succ.index().hash(&mut h);
        }
    }
    h.finish()
}

fn profile_counter(fx: &mut FunctionCx<'_, '_, '_>, key: u64, index: u64) {
    use cranelift_codegen::ir::AtomicRmwOp;
    let mut data = cranelift_module::DataDescription::new();
    data.set_custom_section("rustle_pgo");
    data.set_align(8);
    data.set_used(true);
    let mut bytes = vec![0; 8];
    bytes.extend(key.to_le_bytes());
    bytes.extend(index.to_le_bytes());
    data.define(bytes.into_boxed_slice());
    let id = fx.module.declare_anonymous_data(true, false).unwrap();
    fx.module.define_data(id, &data).unwrap();
    let global = fx.module.declare_data_in_func(id, fx.bcx.func);
    let ptr = fx.bcx.ins().symbol_value(fx.pointer_type, global);
    let one = fx.bcx.ins().iconst(types::I64, 1);
    fx.bcx.ins().atomic_rmw(
        types::I64,
        MemFlagsData::trusted(),
        AtomicRmwOp::Add,
        ptr,
        one,
    );
}
