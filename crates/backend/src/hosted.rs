mod leaf;
mod partition;
// Standard startup, unwind, allocator and libtest follow the pinned rustc ABI.
use super::*;
use rustc_codegen_llvm::LlvmCodegenBackend;
use rustc_middle::util::Providers;
use rustc_session::{CodegenBackendInit, config::PrintRequest};

pub fn backend() -> Box<dyn CodegenBackend> {
    Box::new(Hosted(LlvmCodegenBackend::new()))
}
struct Hosted(Box<dyn CodegenBackend>);
impl CodegenBackend for Hosted {
    fn name(&self) -> &'static str {
        self.0.name()
    }
    fn init(&mut self, s: &EarlySession) -> CodegenBackendInit {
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
            eprintln!(
                r#"rustle: {{"hosted":true,"llvm":true,"llvm_items":{},"rattle_functions":{}}}"#,
                plan.llvm, plan.count
            );
        }
        Box::new((self.0.codegen_crate(tcx), plan))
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
        let (mut modules, work) = self.0.join_codegen(job, s, inc, out, info);
        if plan.count > 0 {
            let name = format!("{}.rustle_quick", info.local_crate_name);
            let path = out.temp_path_for_cgu(rustc_session::config::OutputType::Object, &name);
            plan.assemble(&path)
                .unwrap_or_else(|e| s.dcx().fatal(format!("Rustle: {e}")));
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
        self.0.link(s, m, info, meta, out)
    }
}
