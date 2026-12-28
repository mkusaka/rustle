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
        for (requested, flag) in [
            (cg.profile_generate.enabled(), "-Cprofile-generate"),
            (cg.profile_use.is_some(), "-Cprofile-use"),
            (cg.profile_sample_use.is_some(), "-Cprofile-sample-use"),
            (cg.linker_plugin_lto.enabled(), "-Clinker-plugin-lto"),
            (!cg.passes.is_empty(), "-Cpasses"),
            (!sess.sanitizers().is_empty(), "-Zsanitizer"),
            (z.instrument_xray.as_ref().is_some_and(|x| !x.never), "-Zinstrument-xray"),
            (z.cf_protection != rustc_session::config::CFProtection::None, "-Zcf-protection"),
            (z.patchable_function_entry != Default::default(), "-Zpatchable-function-entry"),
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
