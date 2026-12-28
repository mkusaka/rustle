// Only settings present in the pinned Cranelift x64 ISA. rustc expands
// implications and handles explicit disables before we set these flags.
const RUSTLE_X86_FLAGS: &[(&str, &str)] = &[
    ("cmpxchg16b", "has_cmpxchg16b"),
    ("sse3", "has_sse3"),
    ("ssse3", "has_ssse3"),
    ("sse4.1", "has_sse41"),
    ("sse4.2", "has_sse42"),
    ("popcnt", "has_popcnt"),
    ("avx", "has_avx"),
    ("avx2", "has_avx2"),
    ("fma", "has_fma"),
    ("avxvnni", "has_avx_vnni"),
    ("avx512vnni", "has_avx512vnni"),
    ("bmi1", "has_bmi1"),
    ("bmi2", "has_bmi2"),
    ("avx512bitalg", "has_avx512bitalg"),
    ("avx512dq", "has_avx512dq"),
    ("avx512f", "has_avx512f"),
    ("avx512vl", "has_avx512vl"),
    ("avx512vbmi", "has_avx512vbmi"),
    ("lzcnt", "has_lzcnt"),
];

fn rustle_base_features(sess: &EarlySession) -> Vec<&'static str> {
    let Some(cpu) = sess.opts.cg.target_cpu.as_deref() else {
        return Vec::new();
    };
    let builder = if cpu == NATIVE_CPU {
        cranelift_native::builder_with_options(true).unwrap()
    } else {
        let mut builder = cranelift_codegen::isa::lookup(target_lexicon::Triple::host()).unwrap();
        if builder.enable(cpu).is_err() {
            sess.dcx()
                .fatal("the specified target cpu isn't currently supported by Cranelift.");
        }
        builder
    };
    let isa = builder
        .finish(settings::Flags::new(settings::builder()))
        .unwrap_or_else(|err| {
            sess.dcx()
                .fatal(format!("failed to build TargetIsa: {err}"))
        });
    let flags = isa.isa_flags();
    RUSTLE_X86_FLAGS
        .iter()
        .filter_map(|&(rust, flag)| {
            flags
                .iter()
                .any(|v| v.name == flag && v.as_bool() == Some(true))
                .then_some(rust)
        })
        .collect()
}
