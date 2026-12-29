"""Check parsed options in the backend, including direct rustc and rustdoc use."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/lib.rs"
text = path.read_text()
anchor = "        // Set `config` if not already set."
if text.count(anchor) != 1:
    raise SystemExit("Cranelift backend init changed")
path.write_text(text.replace(anchor, """        // EarlySession has no final Session mitigation or LTO policy yet.
        // Inspect explicit requests only. In particular embed_bitcode defaults
        // to true even when the user supplied no bitcode options.
        let cg = &sess.opts.cg;
        let z = &sess.opts.unstable_opts;
        use rustc_session::config::Passes;
        use rustc_session::config::{DebugInfo, OutputType};
        use rustc_target::spec::SplitDebuginfo;
        // The full Session accessor is unavailable at init. Match its
        // default resolution before rustc writes any requested metadata.
        #[allow(rustc::bad_opt_access)]
        let split = cg.split_debuginfo.unwrap_or(sess.target.split_debuginfo);
        if split != SplitDebuginfo::Off
            && sess.opts.debuginfo != DebugInfo::None
            && sess.opts.output_types.keys().any(|kind| {
                matches!(kind, OutputType::Exe | OutputType::Object | OutputType::Assembly)
            })
        {
            sess.dcx().fatal("Cranelift does not support split DWARF. Use -Csplit-debuginfo=off");
        }
        for (requested, flag) in [
            (sess.opts.output_types.contains_key(&OutputType::LlvmAssembly), "--emit=llvm-ir"),
            (sess.opts.output_types.contains_key(&OutputType::Bitcode), "--emit=llvm-bc"),
            (sess.opts.output_types.contains_key(&OutputType::ThinLinkBitcode), "--emit=thin-link-bitcode"),
            (!matches!(&cg.remark, Passes::Some(list) if list.is_empty()), "-Cremark"),
            (z.codegen_emit_retag.is_some(), "-Zcodegen-emit-retag"),
            (z.lint_llvm_ir, "-Zlint-llvm-ir"),
            (z.function_return != rustc_session::config::FunctionReturn::Keep, "-Zfunction-return"),
            (z.indirect_branch_cs_prefix, "-Zindirect-branch-cs-prefix"),
            (z.retpoline_external_thunk, "-Zretpoline-external-thunk"),
            (z.retpoline, "-Zretpoline"),
            (!z.llvm_target_feature.is_empty(), "-Zllvm-target-feature"),
            (cg.profile_generate.enabled(), "-Cprofile-generate"),
            (cg.profile_use.is_some(), "-Cprofile-use"),
            (cg.profile_sample_use.is_some(), "-Cprofile-sample-use"),
            (cg.linker_plugin_lto.enabled(), "-Clinker-plugin-lto"),
            (!cg.passes.is_empty(), "-Cpasses"),
            (!sess.sanitizers().is_empty(), "-Zsanitizer"),
            (z.instrument_xray.as_ref().is_some_and(|x| !x.never), "-Zinstrument-xray"),
            (matches!(z.cf_protection, rustc_session::config::CFProtection::Branch | rustc_session::config::CFProtection::Full), "-Zcf-protection"),
            (z.thinlto == Some(true), "-Zthinlto"),
            (z.dylib_lto, "-Zdylib-lto"),
            (z.split_lto_unit == Some(true), "-Zsplit-lto-unit"),
            (!z.autodiff.is_empty(), "-Zautodiff"),
            (!z.offload.is_empty(), "-Zoffload"),
            (!z.llvm_plugins.is_empty(), "-Zllvm-plugins"),
            (!z.llvm_module_flag.is_empty(), "-Zllvm-module-flag"),
            (z.llvm_time_trace, "-Zllvm-time-trace"),
            (z.print_llvm_passes, "-Zprint-llvm-passes"),
            (z.time_llvm_passes, "-Ztime-llvm-passes"),
            (z.verify_llvm_ir, "-Zverify-llvm-ir"),
        ] {
            if requested {
                sess.dcx().fatal(format!("{flag} is not supported by Rustle Cranelift"));
            }
        }

""" + anchor))
