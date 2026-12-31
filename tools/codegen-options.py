"""Check parsed options in the backend, including direct rustc and rustdoc use."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/lib.rs"
text = path.read_text().replace("Cranelift version: {}", "Cranelift version: {} (rustle-lsan-v1) (rustle-offload-test-v1) (rustle-offload-elf-v1) (rustle-aarch64-offload-v1) (rustle-rv64-offload-v1) (rustle-aarch64-autodiff-v1) (rustle-rv64-autodiff-v1) (rustle-autodiff-forward-v1) (rustle-autodiff-nott-v1) (rustle-autodiff-nopostopt-v1) (rustle-autodiff-reverse-v1) (rustle-remark-v1) (rustle-xray-entry-v1) (rustle-xray-filter-v1) (rustle-xray-exit-v1) (rustle-xray-skip-entry-v1) (rustle-xray-select-v1) (rustle-xray-mcount-v1) (rustle-xray-thunk-v1) (rustle-aarch64-xray-v1)")
anchor = "        // Set `config` if not already set."
if text.count(anchor) != 1:
    raise SystemExit("Cranelift backend init changed")
text += """
// Cargo probes every workspace platform before choosing build roots.
// These print requests stop rustc before code generation. In particular,
// link-args and native-static-libs must not take this path.
fn rustle_platform_probe(sess: &EarlySession) -> bool {
    use rustc_session::config::PrintKind;
    !sess.opts.prints.is_empty()
        && sess.opts.prints.iter().all(|p| matches!(p.kind,
            PrintKind::FileNames | PrintKind::Sysroot | PrintKind::SplitDebuginfo
            | PrintKind::CrateName | PrintKind::Cfg))
}
"""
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
            let triple = sess.opts.target_triple.to_string();
            if !(2..=5).contains(&dwarf)
                || !(triple == "x86_64-unknown-linux-gnu" || rustle_linux_arm64(&triple)
                    || rustle_linux_rv64(&triple) || crate::toolchain::rustle_bare_binutils(&triple))
            {
                sess.dcx().fatal("Cranelift needs DWARF 2 through 5. Use -Csplit-debuginfo=off");
            }
        }
        // Standalone LSan interposes the allocator without per-access IR
        // instrumentation. rustc uses -nodefaultlibs, so -fsanitize=leak
        // alone can silently omit the runtime. Require it before libc.
        let fuchsia_scs = matches!(sess.opts.target_triple.to_string().as_str(),
            "aarch64-unknown-fuchsia" | "riscv64gc-unknown-fuchsia")
            && sess.sanitizers() == rustc_target::spec::SanitizerSet::SHADOWCALLSTACK;
        let platform_probe = rustle_platform_probe(sess);
        // The session includes sanitizer defaults from the target itself.
        // A query needs no runtime. Explicit overrides still require checks.
        #[allow(rustc::bad_opt_access)]
        let sanitizer_probe = platform_probe && z.sanitizer.is_empty()
            && z.sanitizer_ignorelist.is_empty() && z.sanitizer_recover.is_empty()
            && matches!(sess.opts.target_triple.to_string().as_str(),
                "x86_64-unknown-linux-gnuasan" | "x86_64-unknown-linux-gnumsan"
                | "x86_64-unknown-linux-gnutsan");
        if fuchsia_scs && ((!platform_probe && sess.panic_strategy().unwinds())
            || !z.sanitizer_ignorelist.is_empty() || !z.sanitizer_recover.is_empty())
        {
            sess.dcx().fatal("Fuchsia shadow call stack requires panic=abort without sanitizer overrides");
        }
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
            (!sess.sanitizers().is_empty() && !fuchsia_scs && !sanitizer_probe && !system_lsan, "-Zsanitizer"),
            // Standalone liblsan does not consume compiler-side ignorelists
            // or instrument recoverable accesses.
            (system_lsan && !z.sanitizer_ignorelist.is_empty(), "-Zsanitizer-ignorelist"),
            (system_lsan && !z.sanitizer_recover.is_empty(), "-Zsanitizer-recover"),
            (z.instrument_xray.as_ref().is_some_and(|x| !x.never && !(
                !(x.skip_entry && x.skip_exit)
                && matches!(sess.opts.target_triple.to_string().as_str(),
                    "x86_64-unknown-linux-gnu" | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl")
            )), "-Zinstrument-xray"),
            (z.thinlto == Some(true), "-Zthinlto"),
            (z.dylib_lto, "-Zdylib-lto"),
            (z.split_lto_unit == Some(true), "-Zsplit-lto-unit"),
            (!z.autodiff.is_empty()
                && !(crate::intrinsics::rustle_autodiff_enabled(&z.autodiff)
                    && matches!(sess.opts.target_triple.to_string().as_str(),
                        "x86_64-unknown-linux-gnu"
                        | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                        | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl")), "-Zautodiff"),
            (z.autodiff_post_passes.is_some(), "-Zautodiff-post-passes"),
            // HostMetadata is implemented entirely by rustc_interface
            // and rustc_monomorphize. It skips codegen and linking, and
            // the writer consumes only the first manifest path.
            (!z.offload.is_empty()
                && !(matches!(z.offload.as_slice(), [rustc_session::config::Offload::Host(path)]
                    if std::path::Path::new(path).is_absolute()
                       && std::path::Path::new(path).is_file()
                       && path.ends_with(".elf"))
                    && matches!(sess.opts.target_triple.to_string().as_str(),
                        "x86_64-unknown-linux-gnu"
                        | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                        | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl")
                    && sess.opts.output_types.contains_key(&OutputType::Exe)
                    && sess.opts.output_types.keys().all(|kind| {
                        matches!(kind, OutputType::Exe | OutputType::DepInfo)
                    })
                    && sess.opts.incremental.is_none()
                    && !z.no_link && !z.link_only)
                && !(matches!(z.offload.as_slice(), [rustc_session::config::Offload::Test])
                    && matches!(sess.opts.target_triple.to_string().as_str(),
                        "x86_64-unknown-linux-gnu"
                        | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                        | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl"))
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

        if let [rustc_session::config::Offload::Host(path)] = z.offload.as_slice() {
            use std::io::Read as _;
            // Validate even if this crate contains no live launch site.
            // Cargo splits dep-info on Unicode whitespace. rustc only
            // escapes ASCII spaces, so the rest cannot round-trip.
            if path.chars().any(|c| c != ' ' && c.is_whitespace()) {
                sess.dcx().fatal("OpenMP device path contains unsupported whitespace");
            }
            let mut header = [0; 64];
            if std::fs::File::open(path).and_then(|mut f| f.read_exact(&mut header)).is_err()
                || !rustle_device_header(&header)
            {
                sess.dcx().fatal("expected a little-endian ELF64 OpenMP device image");
            }
        }

""" + anchor) + r'''
// Validate the ELF header only. Device-specific loading belongs to the
// runtime. Also check the bytes being embedded in case the file changed.
fn rustle_device_header(bytes: &[u8]) -> bool {
    bytes.len() >= 64
        && bytes.starts_with(b"\x7fELF\x02\x01\x01")
        && bytes[16..18] != [0, 0] // e_type
        && bytes[18..20] != [0, 0] // e_machine
        && bytes[20..24] == 1u32.to_le_bytes() // e_version
        && bytes[52..54] == 64u16.to_le_bytes() // e_ehsize
}
''')

# Both pinned drivers ask the backend for supported crate types before
# rustc_interface writes dep-info. Recording the image in codegen_crate
# would be too late for Cargo to see a change at the same path.
anchor = "    fn print_version(&self) {"
text = path.read_text()
if text.count(anchor) != 1 or "fn supported_crate_types(" in text:
    raise SystemExit("Unexpected Cranelift crate type query")
path.write_text(text.replace(anchor, """    fn supported_crate_types(&self, sess: &Session) -> Vec<rustc_structures::CrateType> {
        use rustc_structures::CrateType;
        if let [rustc_session::config::Offload::Host(path)] = sess.opts.unstable_opts.offload.as_slice() {
            sess.file_depinfo.borrow_mut().insert(rustc_span::Symbol::intern(path));
            return vec![CrateType::Executable];
        }
        // Match CodegenBackend::supported_crate_types on both pinned hosts.
        vec![
            CrateType::Executable, CrateType::Dylib, CrateType::Rlib, CrateType::StaticLib,
            CrateType::Cdylib, CrateType::ProcMacro, CrateType::Sdylib,
        ]
    }

""" + anchor))

# Cargo probes all crate types at once with --print. Check actual codegen
# after crate-level attributes have also been resolved.
anchor = '        info!("codegen crate {}", tcx.crate_name(LOCAL_CRATE));'
text = path.read_text()
if text.count(anchor) != 1:
    raise SystemExit("Cranelift codegen entry changed")
path.write_text(text.replace(anchor, anchor + """
        if !tcx.sess.opts.unstable_opts.autodiff.is_empty() && self.config.as_ref().unwrap().jit_mode {
            tcx.dcx().fatal("Forward autodiff requires ahead-of-time code generation");
        }
        if !tcx.sess.opts.unstable_opts.offload.is_empty() && self.config.as_ref().unwrap().jit_mode {
            tcx.dcx().fatal("Offload launch requires ahead-of-time code generation");
        }
        if matches!(tcx.sess.opts.unstable_opts.offload.as_slice(),
            [rustc_session::config::Offload::Host(_)])
            && (tcx.crate_types() != [rustc_structures::CrateType::Executable]
                || (tcx.sess.crt_static(None)
                    && !matches!(tcx.sess.opts.target_triple.to_string().as_str(),
                        "aarch64-unknown-linux-musl" | "riscv64gc-unknown-linux-musl")))
        {
            tcx.dcx().fatal("OpenMP Host requires a dynamic GNU executable or a static musl executable");
        }
        if tcx.sess.sanitizers() == rustc_target::spec::SanitizerSet::SHADOWCALLSTACK
            && self.config.as_ref().unwrap().jit_mode
        {
            tcx.dcx().fatal("Fuchsia shadow call stack requires ahead-of-time code generation");
        }
        if tcx.sess.sanitizers() == rustc_target::spec::SanitizerSet::LEAK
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
