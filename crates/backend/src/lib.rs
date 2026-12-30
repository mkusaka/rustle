//! rustc-facing module. Only the versioned Rustle IR crosses the process boundary.
#![feature(rustc_private)]

extern crate rustc_abi;
extern crate rustc_attr_ir;
#[cfg(feature = "llvm")]
extern crate rustc_codegen_llvm;
extern crate rustc_codegen_ssa;
mod hosted;
extern crate rustc_data_structures;
extern crate rustc_driver;
extern crate rustc_hir;
extern crate rustc_metadata;
extern crate rustc_middle;
extern crate rustc_session;
extern crate rustc_span;
extern crate rustc_structures;
extern crate rustc_target;

mod lower;
mod sharing;

use rustc_codegen_ssa::back::archive::ArArchiveBuilderBuilder;
use rustc_codegen_ssa::back::link::link_binary;
use rustc_codegen_ssa::target_features::internal_target_features;
use rustc_codegen_ssa::traits::CodegenBackend;
use rustc_codegen_ssa::{CompiledModules, CrateInfo, TargetConfig};
use rustc_metadata::EncodedMetadata;
use rustc_middle::dep_graph::WorkProductMap;
use rustc_middle::ty::TyCtxt;
use rustc_session::config::{OutFileName, OutputFilenames};
use rustc_session::output::out_filename;
use rustc_session::{EarlySession, IncrCompSession, Session};
use rustc_structures::CrateType;
use std::any::Any;
use std::path::PathBuf;
use std::process::Command;
use std::{env, fs};

// The launcher checks the marker before rustc dlopens the plugin.
const VERSION: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/rustc-version"));
#[unsafe(no_mangle)]
pub static RUSTLE_COMPILER_ID: [u8; VERSION.len()] =
    *include_bytes!(concat!(env!("OUT_DIR"), "/rustc-version"));

// Capability marker checked by both Cargo launchers before loading the plugin.
#[unsafe(no_mangle)]
pub static RUSTLE_CLIF_V1: [u8; 16] = *b"RUSTLE_CLIF_V1\0\0";

// A Cranelift-capable plugin may also include the optional legacy backend.
#[cfg(feature = "llvm")]
#[unsafe(no_mangle)]
pub static RUSTLE_LLVM_V1: [u8; 16] = *b"RUSTLE_LLVM_V1\0\0";

struct Backend;

// The plugin may be loaded directly without either Cargo wrapper.
fn check_clif_only(hosted: bool, adapter: bool) -> Result<(), &'static str> {
    // The native AArch64 host has no Quick or standalone entry adapter.
    // Apply the same restriction to direct plugin loads as to the CLI.
    let arm_host = cfg!(all(
        target_arch = "aarch64",
        target_os = "linux",
        target_env = "gnu"
    ));
    if arm_host && env::var_os("RUSTLE_CLIF_ONLY").is_some_and(|mode| mode == "0") {
        return Err("Linux ARM64 hosts require Cranelift-only mode");
    }
    let Some(mode) = env::var_os("RUSTLE_CLIF_ONLY").or_else(|| arm_host.then(|| "1".into()))
    else {
        return Ok(());
    };
    if mode == "0" {
        return Ok(());
    }
    if mode != "1" {
        return Err("expected RUSTLE_CLIF_ONLY=0 or 1");
    }
    if !hosted
        || env::var("RUSTLE_ENGINE").as_deref() != Ok("cranelift")
        || env::var_os("RUSTLE_OHM_MIR").is_some_and(|v| v == "1")
    {
        return Err("RUSTLE_CLIF_ONLY=1 requires hosted Cranelift");
    }
    if adapter {
        return Err("RUSTLE_CLIF_ONLY=1 conflicts with RUSTLE_MIR_ADAPTER");
    }
    Ok(())
}

#[unsafe(no_mangle)]
pub fn __rustc_codegen_backend() -> Box<dyn CodegenBackend> {
    let hosted = env::var_os("RUSTLE_HOSTED").is_some_and(|v| v == "1");
    if let Err(error) = check_clif_only(hosted, env::var_os("RUSTLE_MIR_ADAPTER").is_some()) {
        eprintln!("rustle: {error}");
        std::process::exit(1);
    }
    if hosted {
        return hosted::backend();
    }
    Box::new(Backend)
}

// Validate the parsed output map before rustc can write partial metadata.
// Direct plugin users and response files do not pass through the Cargo CLI.
fn reject_llvm_outputs(sess: &EarlySession, backend: &str) {
    use rustc_session::config::OutputType;

    for (kind, name) in [
        (OutputType::LlvmAssembly, "llvm-ir"),
        (OutputType::Bitcode, "llvm-bc"),
        (OutputType::ThinLinkBitcode, "thin-link-bitcode"),
    ] {
        if sess.opts.output_types.contains_key(&kind) {
            sess.dcx()
                .fatal(format!("--emit={name} is not supported by {backend}"));
        }
    }
}

impl CodegenBackend for Backend {
    fn init(&mut self, sess: &EarlySession) -> rustc_session::CodegenBackendInit {
        reject_llvm_outputs(sess, "Rustle");
        Default::default()
    }

    fn name(&self) -> &'static str {
        "rustle"
    }

    fn target_cpu(&self, _: &Session) -> String {
        "x86-64".into()
    }

    fn target_config(&self, sess: &EarlySession) -> TargetConfig {
        let abi = sess.target.abi_required_features();
        TargetConfig {
            internal_target_features: internal_target_features::<0>(
                sess,
                |_| Default::default(),
                |name| abi.required.contains(&name),
            ),
            has_reliable_f16: false,
            has_reliable_f16_math: false,
            has_reliable_f16b: false,
            has_reliable_f128: false,
            has_reliable_f128_math: false,
        }
    }

    fn supported_crate_types(&self, _: &Session) -> Vec<CrateType> {
        vec![CrateType::Rlib, CrateType::Executable]
    }

    fn codegen_crate<'tcx>(&self, tcx: TyCtxt<'tcx>) -> Box<dyn Any> {
        let sess = tcx.sess;
        if sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu" {
            sess.dcx()
                .fatal("Rustle only supports x86_64-unknown-linux-gnu");
        }
        if sess.panic_strategy() != rustc_target::spec::PanicStrategy::Abort {
            sess.dcx().fatal("Rustle requires -Cpanic=abort");
        }
        let library = tcx.crate_types() == [CrateType::Rlib];
        if !library && tcx.entry_fn(()).is_some() {
            sess.dcx()
                .fatal("Rustle binaries require #![no_main] with a crate-root fn entry() -> u8");
        }
        if library && env::var_os("RUSTLE_MIR_OUT").is_none() {
            if !sess.opts.unstable_opts.always_encode_mir {
                sess.dcx()
                    .fatal("Rustle libraries must be compiled with -Zalways-encode-mir");
            }
            return Box::new(None::<lower::Program>);
        }
        Box::new(Some(lower::program(tcx)))
    }

    fn join_codegen(
        &self,
        ongoing: Box<dyn Any>,
        sess: &Session,
        _: Option<&IncrCompSession>,
        outputs: &OutputFilenames,
        info: &CrateInfo,
    ) -> (CompiledModules, WorkProductMap) {
        let program = *ongoing.downcast::<Option<lower::Program>>().unwrap();
        if let Some(program) = program {
            if let Some(path) = env::var_os("RUSTLE_MIR_OUT") {
                fs::write(path, program.json())
                    .unwrap_or_else(|e| sess.dcx().fatal(format!("Rustle IR write failed: {e}")));
            }
            if info.crate_types == [CrateType::Executable] && outputs.outputs.should_link() {
                let OutFileName::Real(output) =
                    out_filename(sess, CrateType::Executable, outputs, info.local_crate_name)
                else {
                    sess.dcx().fatal("Rustle needs a file destination");
                };
                compile(sess, program, output);
            }
        }
        (
            CompiledModules {
                modules: vec![],
                allocator_module: None,
            },
            WorkProductMap::default(),
        )
    }

    fn link(
        &self,
        sess: &Session,
        modules: CompiledModules,
        info: CrateInfo,
        metadata: EncodedMetadata,
        outputs: &OutputFilenames,
    ) {
        if info.crate_types == [CrateType::Rlib] {
            // The archive carries rustc metadata, including encoded MIR. Reachable
            // instances are lowered together when compiling the final executable.
            link_binary(
                sess,
                &ArArchiveBuilderBuilder,
                modules,
                info,
                metadata,
                outputs,
                self.name(),
            );
        }
    }
}

fn compile(sess: &Session, program: lower::Program, output: PathBuf) {
    if env::var_os("RUSTLE_ENGINE").is_none_or(|v| v == "rattle" || v == "direct" || v == "o3")
        && (env::var_os("RUSTLE_DRIVER").is_none()
            || env::var_os("RUSTLE_BUILTIN_DRIVER").is_some_and(|v| v == "1"))
    {
        let result = if env::var_os("RUSTLE_MODE").is_some_and(|v| v == "daemon") {
            rustle_transport::compile_incremental(&program.functions, &output, program.mir_ns)
        } else {
            rustle_transport::compile_measured(&program.json(), &output, program.mir_ns)
        };
        result.unwrap_or_else(|err| {
            sess.dcx()
                .fatal(format!("Rustle compilation failed: {err}"))
        });
        sess.dcx().emit_artifact_notification(&output, "link");
        return;
    }
    // Custom drivers and optional reference engines retain the file-based ABI.
    let program = program.json();
    let driver =
        env::var_os("RUSTLE_DRIVER").unwrap_or_else(|| sess.dcx().fatal("RUSTLE_DRIVER not set"));
    let mut path = output.as_os_str().to_os_string();
    path.push(format!(".{}.rustle.json", std::process::id()));
    use std::io::Write;
    let mut file = fs::File::create_new(&path)
        .unwrap_or_else(|e| sess.dcx().fatal(format!("cannot create Rustle IR: {e}")));
    let result = file.write_all(program.as_bytes()).and_then(|_| {
        drop(file);
        Command::new(driver).arg(&path).arg(&output).status()
    });
    let _ = fs::remove_file(&path);
    let status =
        result.unwrap_or_else(|e| sess.dcx().fatal(format!("cannot run Rustle driver: {e}")));
    if !status.success() {
        sess.dcx().fatal(format!("Rustle driver failed ({status})"));
    }
    sess.dcx().emit_artifact_notification(&output, "link");
}
