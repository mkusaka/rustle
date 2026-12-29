"""Check parsed options in the backend, including direct rustc and rustdoc use."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/lib.rs"
text = path.read_text().replace("Cranelift version: {}", "Cranelift version: {} (rustle-lsan-v1) (rustle-offload-test-v1) (rustle-remark-v1) (rustle-xray-entry-v1) (rustle-xray-filter-v1) (rustle-xray-exit-v1) (rustle-xray-skip-entry-v1)")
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
            #[allow(rustc::bad_opt_access)]
            let dwarf = cg.dwarf_version.or(z.dwarf_version).unwrap_or(sess.target.default_dwarf_version);
            if !(2..=5).contains(&dwarf)
                || sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu"
            {
                sess.dcx().fatal("Cranelift needs DWARF 2 through 5. Use -Csplit-debuginfo=off");
            }
        }
        // Standalone LSan interposes the allocator without per-access IR
        // instrumentation. rustc uses -nodefaultlibs, so -fsanitize=leak
        // alone can silently omit the runtime. Require it before libc.
        let system_lsan = sess.sanitizers() == rustc_target::spec::SanitizerSet::LEAK
            && sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu"
            && z.external_clangrt
            && z.pre_link_args == ["-Wl,--push-state,--no-as-needed,-l:liblsan.so,--pop-state"]
            && !cg.target_feature.split(',').any(|f| f == "+crt-static");
        for (requested, flag) in [
            (sess.opts.output_types.contains_key(&OutputType::LlvmAssembly), "--emit=llvm-ir"),
            (sess.opts.output_types.contains_key(&OutputType::Bitcode), "--emit=llvm-bc"),
            (sess.opts.output_types.contains_key(&OutputType::ThinLinkBitcode), "--emit=thin-link-bitcode"),
            (matches!(&cg.remark, Passes::Some(list) if list.iter().any(|s| s != "clif-branch")), "-Cremark"),
            (z.lint_llvm_ir, "-Zlint-llvm-ir"),
            (z.llvm_writable, "-Zllvm-writable"),
            (!z.inline_llvm, "-Zinline-llvm"),
            (!z.llvm_target_feature.is_empty(), "-Zllvm-target-feature"),
            (cg.profile_generate.enabled(), "-Cprofile-generate"),
            (cg.profile_use.is_some(), "-Cprofile-use"),
            (cg.profile_sample_use.is_some(), "-Cprofile-sample-use"),
            (cg.linker_plugin_lto.enabled(), "-Clinker-plugin-lto"),
            (!cg.passes.is_empty(), "-Cpasses"),
            (!sess.sanitizers().is_empty() && !system_lsan, "-Zsanitizer"),
            // Standalone liblsan does not consume compiler-side ignorelists
            // or instrument recoverable accesses.
            (system_lsan && !z.sanitizer_ignorelist.is_empty(), "-Zsanitizer-ignorelist"),
            (system_lsan && !z.sanitizer_recover.is_empty(), "-Zsanitizer-recover"),
            (z.instrument_xray.as_ref().is_some_and(|x| !x.never && !(
                // Forced entries bypass loop and instruction-count filters.
                x.always && !(x.skip_entry && x.skip_exit)
                && (x.skip_exit || !matches!(z.function_return, rustc_session::config::FunctionReturn::ThunkExtern))
                && z.patchable_function_entry == Default::default()
                && matches!(z.instrument_mcount, rustc_session::config::InstrumentMcount::Disabled)
                && matches!(z.cf_protection, rustc_session::config::CFProtection::None)
                && sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu"
            )), "-Zinstrument-xray"),
            (z.thinlto == Some(true), "-Zthinlto"),
            (z.dylib_lto, "-Zdylib-lto"),
            (z.split_lto_unit == Some(true), "-Zsplit-lto-unit"),
            (!z.autodiff.is_empty(), "-Zautodiff"),
            // HostMetadata is implemented entirely by rustc_interface
            // and rustc_monomorphize. It skips codegen and linking, and
            // the writer consumes only the first manifest path.
            (!z.offload.is_empty()
                && !(matches!(z.offload.as_slice(), [rustc_session::config::Offload::Test])
                    && sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu")
                && !(matches!(z.offload.as_slice(),
                [rustc_session::config::Offload::HostMetadata(path)] if !path.is_empty())
                && sess.opts.output_types.contains_key(&OutputType::Metadata)
                && sess.opts.output_types.keys().all(|kind| {
                    matches!(kind, OutputType::Metadata | OutputType::DepInfo)
                })), "-Zoffload"),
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

# Cargo probes all crate types at once with --print. Check actual codegen
# after crate-level attributes have also been resolved.
anchor = '        info!("codegen crate {}", tcx.crate_name(LOCAL_CRATE));'
text = path.read_text()
if text.count(anchor) != 1:
    raise SystemExit("Cranelift codegen entry changed")
path.write_text(text.replace(anchor, anchor + """
        if !tcx.sess.opts.unstable_opts.offload.is_empty() && self.config.as_ref().unwrap().jit_mode {
            tcx.dcx().fatal("Offload launch requires ahead-of-time code generation");
        }
        if !tcx.sess.sanitizers().is_empty()
            && (self.config.as_ref().unwrap().jit_mode
                || !tcx.crate_types().iter().all(|t| matches!(
                    t, rustc_structures::CrateType::Executable | rustc_structures::CrateType::Rlib
                )))
        {
            tcx.dcx().fatal("System LeakSanitizer requires an AOT executable or rlib");
        }
"""))

# Both decisions occur during MIR lowering while source spans are live.
path = path.with_name("base.rs")
text = path.read_text()
anchor = "                    let test_zero = if is_inverted { !test_zero } else { test_zero };"
taken = "                        if taken {"
if text.count(anchor) != 1 or text.count(taken) != 1:
    raise SystemExit("Unexpected CLIF branch peephole")
text = text.replace(anchor, anchor + """
                    use rustc_session::config::Passes;
                    let remark = match &fx.tcx.sess.opts.cg.remark {
                        Passes::All => true,
                        Passes::Some(names) => names.iter().any(|s| s == "clif-branch"),
                    };
                    if remark && is_inverted {
                        fx.tcx.dcx().span_note(source_info.span, "clif-branch: folded comparison with zero into branch");
                    }""")
text = text.replace(taken, """                        if remark {
                            fx.tcx.dcx().span_note(source_info.span, "clif-branch: replaced known branch with a jump");
                        }
""" + taken)
path.write_text(text)
