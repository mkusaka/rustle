mod leaf;
mod partition;
mod quick_object;
// Standard startup, unwind, allocator and libtest follow the pinned rustc ABI.
use super::*;
#[cfg(feature = "llvm")]
use rustc_codegen_llvm::LlvmCodegenBackend;
use rustc_middle::util::Providers;
use rustc_session::{CodegenBackendInit, config::PrintRequest};

// Wall time inside each provider/backend call. A backend may perform
// work asynchronously between codegen_crate and join_codegen, so these
// intervals are not a sum of all worker CPU time.
struct PhaseTimer(Option<std::time::Instant>);

impl PhaseTimer {
    fn start() -> Self {
        Self(
            (env::var_os("RUSTLE_TIMINGS").is_some_and(|v| v == "1")).then(std::time::Instant::now),
        )
    }

    fn mark(&mut self, phase: &str) {
        if let Some(start) = &mut self.0 {
            let elapsed_ns = start.elapsed().as_nanos();
            eprintln!(
                "rustle-timing: {}",
                serde_json::json!({
                    "pid": std::process::id(), "phase": phase, "elapsed_ns": elapsed_ns,
                })
            );
            *start = std::time::Instant::now();
        }
    }
}

pub fn backend() -> Box<dyn CodegenBackend> {
    if env::var("RUSTLE_ENGINE").as_deref() == Ok("cranelift") {
        return Box::new(Hosted(cranelift()));
    }
    #[cfg(feature = "llvm")]
    {
        Box::new(Hosted(LlvmCodegenBackend::new()))
    }
    #[cfg(not(feature = "llvm"))]
    {
        eprintln!("rustle: LLVM backend disabled, select RUSTLE_ENGINE=cranelift");
        std::process::exit(1)
    }
}

// Use rustc's loader and factory signature. The Rust plugin ABI is unstable.
// External builds need a version stamp from the compiler that built them.
fn cranelift() -> Box<dyn CodegenBackend> {
    fn reject() -> ! {
        eprintln!(
            "rustle: expected the matching Cranelift component or a versioned Cranelift build"
        );
        std::process::exit(1)
    }
    let file = env::var_os("RUSTLE_CLIF_BACKEND")
        .and_then(|p| fs::canonicalize(p).ok())
        .unwrap_or_else(|| reject());
    // A resident worker runs rustc_driver from rustle-rustc, not bin/rustc.
    // Use the compiler installation for component discovery. An explicit
    // target --sysroot must never authorize an unstamped codegen plugin.
    let dir = rustc_session::config::Sysroot::new(None)
        .default
        .join("lib/rustlib")
        .join(rustc_session::config::host_tuple())
        .join("codegen-backends");
    let mut stamp = file.as_os_str().to_os_string();
    stamp.push(".rustc-version");
    let compatible = match fs::symlink_metadata(&stamp) {
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => dir
            .canonicalize()
            .is_ok_and(|path| file.parent() == Some(path.as_path())),
        Ok(_) => fs::read(stamp)
            .is_ok_and(|v| v == VERSION[b"RUSTLE_RUSTC_V1\0".len()..VERSION.len() - 1]),
        Err(_) => false,
    };
    if !file.file_name().and_then(|s| s.to_str()).is_some_and(|n| {
        (n.starts_with("librustc_codegen_cranelift-") && n.ends_with(".so"))
            || n == "librustc_codegen_cranelift.so"
    }) || !compatible
    {
        reject()
    }
    type Factory = fn() -> Box<dyn CodegenBackend>;
    // SAFETY: as for -Zcodegen-backend, the toolchain and any explicitly
    // selected native plugins must be trusted and built for this rustc_driver.
    // The loader retains its handle for the lifetime of every produced object.
    let make = unsafe {
        rustc_metadata::load_symbol_from_dylib::<Factory>(&file, "__rustc_codegen_backend")
    }
    .unwrap_or_else(|_| reject());
    let cg = make();
    if cg.name() != "cranelift" {
        reject()
    }
    cg
}
struct Hosted(Box<dyn CodegenBackend>);
impl CodegenBackend for Hosted {
    fn name(&self) -> &'static str {
        self.0.name()
    }
    fn init(&mut self, s: &EarlySession) -> CodegenBackendInit {
        if self.0.name() == "cranelift" {
            reject_llvm_outputs(s, "Rustle Cranelift");
            let cg = &s.opts.cg;
            use rustc_session::config::{DebugInfo, OutputType};
            use rustc_target::spec::SplitDebuginfo;
            // The full Session accessor is unavailable at init. Match its
            // default resolution before rustc writes any requested metadata.
            #[allow(rustc::bad_opt_access)]
            let split = cg.split_debuginfo.unwrap_or(s.target.split_debuginfo);
            if split != SplitDebuginfo::Off
                && !env::var("RUSTLE_CLIF_VERSION").is_ok_and(|version| {
                    version
                        .split_ascii_whitespace()
                        .any(|token| token == "(rustle-dwo-v1)")
                })
                && s.opts.debuginfo != DebugInfo::None
                && s.opts.output_types.keys().any(|kind| {
                    matches!(
                        kind,
                        OutputType::Exe | OutputType::Object | OutputType::Assembly
                    )
                })
            {
                s.dcx()
                    .fatal("Cranelift does not support split DWARF. Use -Csplit-debuginfo=off");
            }
            let clif_lto = env::var("RUSTLE_CLIF_VERSION").is_ok_and(|line| {
                line.split_ascii_whitespace()
                    .any(|marker| marker == "(rustle-lto-v1)")
            });
            let clif_pgo = env::var("RUSTLE_CLIF_VERSION").is_ok_and(|line| {
                line.split_ascii_whitespace()
                    .any(|marker| marker == "(rustle-pgo-v1)")
            });
            let system_sanitizer = env::var("RUSTLE_CLIF_VERSION").is_ok_and(|line| {
                let requested = s.sanitizers();
                line.split_ascii_whitespace().any(|marker| {
                    (requested == rustc_target::spec::SanitizerSet::LEAK
                        && marker == "(rustle-lsan-v1)")
                        || (requested == rustc_target::spec::SanitizerSet::ADDRESS
                            && marker == "(rustle-asan-access-v1)")
                        || (requested == rustc_target::spec::SanitizerSet::THREAD
                            && marker == "(rustle-tsan-access-v1)")
                })
            });
            if (cg.linker_plugin_lto.enabled() && !clif_lto)
                || (!clif_pgo && (cg.profile_use.is_some() || cg.profile_generate.enabled()))
                || (!system_sanitizer && !s.sanitizers().is_empty())
            {
                s.dcx().fatal(
                    "Rustle Cranelift does not support linker-plugin LTO, PGO or sanitizers",
                );
            }
        }
        self.0.init(s)
    }
    fn print(&self, r: &PrintRequest, o: &mut String, s: &Session) {
        self.0.print(r, o, s)
    }
    fn target_config(&self, s: &EarlySession) -> TargetConfig {
        self.0.target_config(s)
    }
    fn supported_crate_types(&self, s: &Session) -> Vec<CrateType> {
        self.0.supported_crate_types(s)
    }
    fn print_passes(&self) {
        self.0.print_passes()
    }
    fn print_version(&self) {
        self.0.print_version()
    }
    fn has_zstd(&self) -> bool {
        self.0.has_zstd()
    }
    fn has_mnemonic(&self, s: &Session, m: &str) -> bool {
        self.0.has_mnemonic(s, m)
    }
    fn provide(&self, p: &mut Providers) {
        self.0.provide(p);
        partition::install(p)
    }
    fn target_cpu(&self, s: &Session) -> String {
        self.0.target_cpu(s)
    }
    fn codegen_crate<'tcx>(&self, tcx: TyCtxt<'tcx>) -> Box<dyn Any> {
        let plan = partition::take(tcx);
        if env::var_os("RUSTLE_TRACE").is_some_and(|v| v == "1") {
            let clif = self.0.name() == "cranelift";
            eprintln!(
                "rustle: {}",
                serde_json::json!({
                    "hosted":true, "llvm":!clif, "llvm_items":if clif {0} else {plan.remaining},
                    "cranelift_items":if clif {plan.remaining} else {0},
                    "backend":self.0.name(), "rattle_functions":plan.count
                })
            );
        }
        let mut timer = PhaseTimer::start();
        let job = self.0.codegen_crate(tcx);
        timer.mark("backend_codegen");
        Box::new((job, plan))
    }
    fn join_codegen(
        &self,
        ongoing: Box<dyn Any>,
        s: &Session,
        inc: Option<&IncrCompSession>,
        out: &OutputFilenames,
        info: &CrateInfo,
    ) -> (CompiledModules, WorkProductMap) {
        let (job, plan) = *ongoing
            .downcast::<(Box<dyn Any>, partition::Plan)>()
            .unwrap();
        let mut timer = PhaseTimer::start();
        let (mut modules, work) = self.0.join_codegen(job, s, inc, out, info);
        timer.mark("backend_join");
        if plan.count > 0 {
            let name = format!("{}.rustle_quick", info.local_crate_name);
            let path = out.temp_path_for_cgu(rustc_session::config::OutputType::Object, &name);
            plan.assemble(&path)
                .unwrap_or_else(|e| s.dcx().fatal(format!("Rustle: {e}")));
            timer.mark("quick_assemble");
            modules.modules.push(rustc_codegen_ssa::CompiledModule {
                name,
                kind: rustc_codegen_ssa::ModuleKind::Regular,
                object: Some(path),
                global_asm_object: None,
                dwarf_object: None,
                bytecode: None,
                assembly: None,
                llvm_ir: None,
            });
        }
        (modules, work)
    }
    fn link(
        &self,
        s: &Session,
        m: CompiledModules,
        info: CrateInfo,
        meta: EncodedMetadata,
        out: &OutputFilenames,
    ) {
        let mut timer = PhaseTimer::start();
        self.0.link(s, m, info, meta, out);
        timer.mark("backend_link");
    }
}
