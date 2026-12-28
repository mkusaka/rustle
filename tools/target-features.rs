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
    let mut features: Vec<_> = RUSTLE_X86_FLAGS
        .iter()
        .filter_map(|&(rust, flag)| {
            flags
                .iter()
                .any(|v| v.name == flag && v.as_bool() == Some(true))
                .then_some(rust)
        })
        .collect();

    // The CLIF settings only describe features used by its instruction
    // selector. Rust target_feature cfg also covers CPU capabilities used
    // by stdarch and inline assembly. Supply these before rustc applies
    // -Ctarget-feature, so explicit disables always take precedence.
    match cpu {
        "x86-64-v2" => features.push("lahfsahf"),
        "x86-64-v3" | "x86-64-v4" | "haswell" | "core-avx2" | "broadwell" | "skylake"
        | "skylake-avx512" | "skx" | "znver1" | "znver2" | "znver3" | "znver4" => {
            features.extend(["lahfsahf", "f16c", "movbe", "xsave"]);
            // The pinned Zen presets omit AVX2 despite targeting Zen CPUs.
            if cpu.starts_with("znver") {
                features.push("avx2");
            }
            if matches!(cpu, "x86-64-v4" | "skylake-avx512" | "skx" | "znver4") {
                features.extend(["avx512bw", "avx512cd"]);
            }
        }
        #[cfg(target_arch = "x86_64")]
        NATIVE_CPU => {
            // Detect each feature independently. E.g. AVX2 by itself does
            // not imply F16C on a host with a restricted virtual CPU.
            for (name, enabled) in [
                ("f16c", std::is_x86_feature_detected!("f16c")),
                ("movbe", std::is_x86_feature_detected!("movbe")),
                ("xsave", std::is_x86_feature_detected!("xsave")),
                ("avx512bw", std::is_x86_feature_detected!("avx512bw")),
                ("avx512cd", std::is_x86_feature_detected!("avx512cd")),
            ] {
                if enabled {
                    features.push(name);
                }
            }
            // LAHF/SAHF in 64-bit mode has no std detection macro.
            use std::arch::x86_64::__cpuid;
            if __cpuid(0x8000_0000).eax >= 0x8000_0001 && __cpuid(0x8000_0001).ecx & 1 != 0 {
                features.push("lahfsahf");
            }
        }
        _ => {}
    }
    features
}
