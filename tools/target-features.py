"""Keep x86-64 Rust cfg and Cranelift ISA flags in sync."""
import sys
import tomllib
from pathlib import Path

source = Path(sys.argv[1]) / "src/lib.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit("Unexpected Cranelift target configuration")
    text = text.replace(old, new)


# target-lexicon defaults UEFI and Cygwin to ELF. The pinned rustc targets
# use COFF and Windows calling conventions even without "windows" in the name.
replace("match back::versioned_llvm_target(sess).parse() {\n        Ok(tuple) => tuple,", """
    match back::versioned_llvm_target(sess).parse::<target_lexicon::Triple>() {
        Ok(mut tuple) => {
            if sess.target.arch == rustc_target::spec::Arch::AArch64
                && sess.target.pointer_width == 32
            {
                sess.dcx().fatal("Cranelift cannot emit AArch64 ILP32 objects");
            }
            if sess.target.is_like_windows
                && sess.target.binary_format == rustc_target::spec::BinaryFormat::Coff
            {
                tuple.binary_format = target_lexicon::BinaryFormat::Coff;
                tuple.operating_system = target_lexicon::OperatingSystem::Windows;
            }
            tuple
        },""")

replace("        Some(NATIVE_CPU) => cranelift_native::builder_with_options(true).unwrap(),", """
        Some(NATIVE_CPU) if sess.opts.target_triple.to_string() != rustc_session::config::host_tuple() => {
            sess.dcx().fatal("Cranelift requires an explicit CPU for cross-target native requests");
        }
        Some(NATIVE_CPU) => cranelift_native::builder_with_options(true).unwrap(),""")
replace("                builder.enable(sess.target.cpu.as_ref()).unwrap();", """
                if sess.target.cpu.as_ref() != "generic" && builder.enable(sess.target.cpu.as_ref()).is_err() {
                    sess.dcx().fatal("Cranelift does not support the target's default CPU");
                }""")
replace("            if sess.target.is_like_windows", """            if matches!(tuple.architecture,
                target_lexicon::Architecture::Aarch64(target_lexicon::Aarch64Architecture::Aarch64be))
                && !rustle_be8(sess)
            {
                sess.dcx().fatal("Cranelift cannot emit big-endian AArch64 objects");
            }
            if sess.target.binary_format == rustc_target::spec::BinaryFormat::Elf {
                tuple.binary_format = target_lexicon::BinaryFormat::Elf;
            }
            if sess.target.is_like_windows""")

# Preserve the version used in LC_BUILD_VERSION and the simulator platform.
# For ELF systems unknown to target-lexicon only the ISA and SysV ABI are
# needed here. rustc retains the actual target for cfg and linking.
replace("    match back::versioned_llvm_target(sess).parse::<target_lexicon::Triple>() {", """
    let raw = back::versioned_llvm_target(sess);
    let normalized = if let Some(base) = raw.strip_suffix("-simulator")
        && sess.target.is_like_darwin
    {
        format!("{base}-sim")
    } else if let Some(base) = raw.strip_suffix("-solaris2.11") {
        format!("{base}-solaris")
    } else if let Some(base) = raw.strip_suffix("-helenos").or_else(|| raw.strip_suffix("-managarm-mlibc"))
        && sess.target.binary_format == rustc_target::spec::BinaryFormat::Elf
    {
        format!("{base}-none-elf")
    } else {
        raw.into_owned()
    };
    match normalized.parse::<target_lexicon::Triple>() {""")
replace("                Os::None => vec![],", "")
# AAPCS64 uses H registers or raw integer payloads on soft-float targets.
replace("has_reliable_f16b: false,", """// Cargo probes unselected ARM platforms with no Cranelift ISA,
            // including ILP32 and arm64e. Use the platform ABI for those
            // queries only. Codegen still requires a tested carrier.
            has_reliable_f16b: rustle_aarch64_fp_abi(sess)
                || matches!(sess.opts.target_triple.to_string().as_str(),
                    "aarch64-unknown-none-softfloat" | "aarch64v8r-unknown-none-softfloat"
                    // BE8 uses raw H or soft-float W registers and right-justified stack slots.
                    | "aarch64_be-unknown-linux-gnu" | "aarch64_be-unknown-linux-musl"
                    | "aarch64_be-unknown-netbsd" | "aarch64_be-unknown-hermit"
                    | "aarch64_be-unknown-none-softfloat")
                || (rustle_platform_probe(sess) && (matches!(sess.target.arch, Arch::Arm | Arch::Arm64EC)
                    || (sess.target.arch == Arch::AArch64 && (sess.target.pointer_width == 32
                        || sess.opts.target_triple.to_string().starts_with("arm64e-"))))),""")
text += """
// Restrict both bfloat16 and narrow SIMD carriers to tested hard-float ABIs.
fn rustle_aarch64_fp_abi(sess: &EarlySession) -> bool {
    matches!(
        sess.opts.target_triple.to_string().as_str(),
        "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
        | "aarch64-unknown-none" | "aarch64-linux-android"
        | "aarch64-unknown-linux-ohos" | "aarch64-unknown-fuchsia"
        | "aarch64-unknown-freebsd" | "aarch64-unknown-netbsd" | "aarch64-unknown-openbsd"
        | "aarch64-kmc-solid_asp3" | "aarch64-nintendo-switch-freestanding"
        | "aarch64-oe-linux-gnu" | "aarch64-unknown-helenos"
        | "aarch64-unknown-illumos" | "aarch64-unknown-l4re-uclibc"
        | "aarch64-unknown-managarm-mlibc" | "aarch64-unknown-nto-qnx700"
        | "aarch64-unknown-nto-qnx710" | "aarch64-unknown-nto-qnx710_iosock"
        | "aarch64-unknown-qnx" | "aarch64-unknown-redox"
        | "aarch64-unknown-trusty" | "aarch64-wrs-vxworks"
        | "aarch64-unknown-hermit" | "aarch64-unknown-hyperlight"
        | "aarch64-unknown-linux-pauthtest" | "aarch64-unknown-nuttx"
        | "aarch64-unknown-qtee" | "aarch64-unknown-teeos"
        | "aarch64v8r-unknown-none" | "aarch64-unknown-uefi"
        | "aarch64-apple-darwin" | "aarch64-apple-ios" | "aarch64-apple-ios-macabi"
        | "aarch64-apple-ios-sim" | "aarch64-apple-tvos" | "aarch64-apple-tvos-sim"
        | "aarch64-apple-visionos" | "aarch64-apple-visionos-sim"
        | "aarch64-apple-watchos" | "aarch64-apple-watchos-sim"
        | "aarch64-pc-windows-msvc" | "aarch64-pc-windows-gnullvm" | "aarch64-uwp-windows-msvc"
    )
}
"""

replace("""        // FIXME(f16_f128): `rustc_codegen_llvm` currently disables support on Windows GNU
        // targets due to GCC using a different ABI than LLVM. Therefore `f16` and `f128`
        // won't be available when using a LLVM-built sysroot.
        let has_reliable_f16_f128 =""",
        """        // MinGW's remaining half-precision ABI mismatch does not
        // affect binary128. Both the Rust ABI and compiler-builtins calls
        // use indirect f128 arguments and a hidden result pointer here.
        let has_reliable_f16 =""")
replace("has_reliable_f16: has_reliable_f16_f128,", "has_reliable_f16,")
replace("has_reliable_f16_math: has_reliable_f16_f128,", "has_reliable_f16_math: has_reliable_f16,")
replace("let has_reliable_f128_math = has_reliable_f16_f128 && sess.target.env == Env::Gnu;",
        """let has_reliable_f128 = !matches!(sess.target.arch, Arch::AmdGpu | Arch::Nvptx64 | Arch::PowerPC)
            && !(sess.target.arch == Arch::PowerPC64 && sess.target.endian == rustc_abi::Endian::Big);
        let has_reliable_f128_math = has_reliable_f128 && sess.target.env == Env::Gnu
            && sess.target.os == Os::Linux && sess.target.pointer_width > 32;""")
replace("has_reliable_f128: has_reliable_f16_f128,", "has_reliable_f128,")

replace("        // FIXME return the actually used target features. this is necessary for #[cfg(target_feature)]\n", "")
replace("            internal_target_features: UnordSet::from_iter(target_features),", """
            internal_target_features: if sess.target.arch == Arch::X86_64 && !rustle_softfloat(sess) {
                rustle_target_features(sess, &target_features)
            } else {
                UnordSet::from_iter(target_features)
            },""")
replace("Cranelift version: {}", "Cranelift version: {} (rustle-medium-v1) (rustle-kernel-v1) (rustle-large-static-v1) (rustle-static-reloc-v1) (rustle-aarch64-static-reloc-v1) (rustle-aarch64-large-static-v1) (rustle-rv64-static-reloc-v1) (rustle-tls-exec-v1) (rustle-aarch64-tls-exec-v1) (rustle-tls-ld-v1) (rustle-emutls-v1) (rustle-aarch64-emutls-v1)")
anchor = "    fn init(&mut self, sess: &EarlySession) -> CodegenBackendInit {"
replace(anchor, anchor + """
        // Reject incompatible requests before rustc can publish metadata.
        let triple = sess.opts.target_triple.to_string();
        #[allow(rustc::bad_opt_access)]
        if triple == "x86_64-unknown-linux-gnu" {
            use rustc_target::spec::{CodeModel, RelocModel};
            if !matches!(sess.opts.cg.code_model, None | Some(CodeModel::Small | CodeModel::Kernel | CodeModel::Medium))
                && !(sess.opts.cg.code_model == Some(CodeModel::Large)
                    && sess.relocation_model() == RelocModel::Static)
            {
                sess.dcx().fatal("Rustle requires the default code model, -Ccode-model=small, kernel, medium or large with static relocation");
            }
            if !matches!(sess.opts.cg.relocation_model, None | Some(RelocModel::Pic | RelocModel::Pie | RelocModel::Static)) {
                sess.dcx().fatal("Rustle supports -Crelocation-model=pic, pie, default or static");
            }
        } else if rustle_linux_arm64(&triple) {
            use rustc_target::spec::{CodeModel, RelocModel};
            if !matches!(sess.opts.cg.code_model, None | Some(CodeModel::Small))
                && !(sess.opts.cg.code_model == Some(CodeModel::Large)
                    && sess.relocation_model() == RelocModel::Static)
            {
                sess.dcx().fatal("AArch64 Linux requires -Ccode-model=small or large with static relocation");
            }
            if !matches!(sess.opts.cg.relocation_model, None | Some(RelocModel::Pic | RelocModel::Pie | RelocModel::Static)) {
                sess.dcx().fatal("Rustle supports -Crelocation-model=pic, pie, default or static");
            }
        } else if rustle_linux_rv64(&triple) {
            use rustc_target::spec::{CodeModel, RelocModel};
            if !matches!(sess.opts.cg.code_model, None | Some(CodeModel::Small | CodeModel::Medium)) {
                let abi = if triple.ends_with("-musl") { "musl" } else { "GNU" };
                sess.dcx().fatal(format!("RV64GC {abi}/Linux requires -Ccode-model=small or medium"));
            }
            if !matches!(sess.opts.cg.relocation_model, None | Some(RelocModel::Pic | RelocModel::Pie | RelocModel::Static)) {
                sess.dcx().fatal("Rustle supports -Crelocation-model=pic, pie, default or static");
            }
        }
        if rustle_elf_tls_models(&triple) {
            use rustc_target::spec::TlsModel;
            // Cargo probes output filenames for every crate type in one
            // request, including shared libraries even for an executable.
            use rustc_session::config::PrintKind;
            let file_probe = sess.opts.prints.iter().any(|p| p.kind == PrintKind::FileNames)
                && sess.opts.prints.iter().all(|p| matches!(p.kind,
                    PrintKind::FileNames | PrintKind::Sysroot | PrintKind::SplitDebuginfo
                    | PrintKind::CrateName | PrintKind::Cfg));
            // EarlySession has no TyCtxt. Check explicit output kinds before
            // metadata emission and check resolved crate types in codegen_crate.
            #[allow(rustc::bad_opt_access)]
            let requested_types = &sess.opts.crate_types;
            if sess.tls_model() == TlsModel::LocalExec
                && rustle_shared_output(requested_types) && !file_probe
            {
                sess.dcx().fatal("local-exec TLS cannot be linked into a shared library");
            }
        }
        #[allow(rustc::bad_opt_access)]
        if !crate::constant::rustle_emutls_target(&triple)
            && sess.opts.unstable_opts.tls_model == Some(rustc_target::spec::TlsModel::Emulated)
        {
            sess.dcx().fatal("Rustle emulated TLS is unavailable for this target");
        }
""")
replace('    flags_builder.set("is_pic", if jit { "false" } else { "true" }).unwrap();', """
    // PIE keeps PIC addressing. rustc selects the executable link mode.
    // Imported data uses an absolute address in static x64 code. Local
    // symbols can retain RIP-relative addressing in the small and kernel
    // models. Both place the image within a signed 32-bit displacement.
    // AArch64 uses ADRP+ADD for nearby symbols and a literal address
    // for far symbols when static relocation is requested.
    let triple = sess.opts.target_triple.to_string();
    let static_elf = (triple == "x86_64-unknown-linux-gnu" || rustle_linux_arm64(&triple))
        && sess.relocation_model() == rustc_target::spec::RelocModel::Static;
    // COFF has no ELF GOT page relocations. Use native address relocations.
    let arm_coff = sess.target.arch == Arch::AArch64
        && target_tuple.binary_format == BinaryFormat::Coff;
    flags_builder.set("is_pic", if jit || static_elf || arm_coff { "false" } else { "true" }).unwrap();""")
replace("    let isa_builder = match sess.opts.cg.target_cpu.as_deref() {",
        "    let mut isa_builder = match sess.opts.cg.target_cpu.as_deref() {")
replace("    match isa_builder.finish(flags) {", """
    if sess.target.arch == Arch::X86_64 && !rustle_softfloat(sess) {
        for &(rust, flag) in RUSTLE_X86_FLAGS {
            let enabled = sess.internal_target_features.contains(&Symbol::intern(rust));
            isa_builder.set(flag, if enabled { "true" } else { "false" }).unwrap();
        }
    }
    match isa_builder.finish(flags) {""")
# A preset unavailable to the CLIF selector can still describe the
# supported cfg and mapped ISA flags. Keep rejecting unknown names.
replace("            if builder.enable(value).is_err() {", """
            // AArch64 and RV64 CPU names are validated in target_config. Apply the
            // resolved feature set below, never a raw Cranelift setting.
            if !matches!(sess.target.arch, Arch::AArch64 | Arch::RiscV64) && builder.enable(value).is_err()
                && !(sess.target.arch == Arch::X86_64 && !rustle_softfloat(sess)
                     && rustle_cpu_preset(value).is_some()) {""")
replace("    fn print_version(&self) {", """
    fn print(&self, req: &rustc_session::config::PrintRequest, out: &mut String, sess: &Session) {
        let triple = sess.opts.target_triple.to_string();
        if (sess.target.arch == Arch::X86_64 && sess.target.os == Os::Linux)
            || (matches!(sess.target.arch, Arch::AArch64 | Arch::RiscV64) && !rustle_softfloat(sess)
                && matches!(req.kind, rustc_session::config::PrintKind::TargetCPUs
                    | rustc_session::config::PrintKind::TargetFeatures))
            || (rustle_elf_tls_models(&triple)
                && matches!(req.kind, rustc_session::config::PrintKind::TlsModels))
            || ((rustle_linux_arm64(&triple) || rustle_linux_rv64(&triple))
                && matches!(req.kind, rustc_session::config::PrintKind::StackProtectorStrategies
                    | rustc_session::config::PrintKind::CodeModels
                    | rustc_session::config::PrintKind::RelocationModels))
        {
            let jit = self.config.as_ref().is_some_and(|config| config.jit_mode);
            rustle_print_target(req, out, sess, jit);
        }
    }

    fn print_version(&self) {""")
anchor = "        if config.jit_mode && !sess.opts.output_types.should_codegen() {"
replace(anchor, """        if config.jit_mode
            && crate::constant::rustle_emutls_target(&sess.opts.target_triple.to_string())
            && (rustle_tlsdesc(&sess.opts.target_triple.to_string(), sess.tls_model())
                || matches!(sess.tls_model(),
            rustc_target::spec::TlsModel::LocalDynamic | rustc_target::spec::TlsModel::InitialExec
                | rustc_target::spec::TlsModel::LocalExec | rustc_target::spec::TlsModel::Emulated))
        {
            sess.dcx().fatal("Rustle non-default TLS models require object emission");
        }
""" + anchor)
# The crate type can also be supplied through source attributes.
anchor = "    fn codegen_crate(&self, tcx: TyCtxt<'_>) -> Box<dyn Any> {"
replace(anchor, anchor + """
        if crate::rustle_elf_tls_models(&tcx.sess.opts.target_triple.to_string())
            && tcx.sess.tls_model() == rustc_target::spec::TlsModel::LocalExec
            && rustle_shared_output(tcx.crate_types())
        {
            tcx.dcx().fatal("local-exec TLS cannot be linked into a shared library");
        }""")
base = source.with_name("base.rs")
body = base.read_text()
anchor = "    func.signature = sig;"
if body.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift function initialization")
base.write_text(body.replace(anchor, anchor + """
    func.rustle_local_dynamic = (matches!(tcx.sess.target.os,
            rustc_target::spec::Os::Fuchsia | rustc_target::spec::Os::Android)
        && crate::rustle_tlsdesc(&tcx.sess.opts.target_triple.to_string(), tcx.sess.tls_model()))
        || (tcx.sess.tls_model() == rustc_target::spec::TlsModel::LocalDynamic
            && tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
            && crate::rustle_elf_tls_models(&tcx.sess.opts.target_triple.to_string()));"""))
aot = source.with_name("driver") / "aot.rs"
module = aot.read_text()
anchor = "ObjectModule::new(builder)"
if module.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift object constructor")
aot.write_text(module.replace(anchor, """{
            use rustc_target::spec::TlsModel;
            let module = ObjectModule::new(builder);
            let triple = tcx.sess.opts.target_triple.to_string();
            // Keep the emitter's fixed-width GOT pairs until object lowering,
            // where medlow and medany can select their exact relocation kinds.
            #[allow(rustc::bad_opt_access)]
            let module = if crate::rustle_linux_rv64(&triple)
                && tcx.sess.relocation_model() == rustc_target::spec::RelocModel::Static
            {
                module.rustle_rv64_static(
                    tcx.sess.opts.cg.code_model == Some(rustc_target::spec::CodeModel::Small))
            } else {
                module
            };
            if crate::rustle_elf_tls_models(&triple)
                && matches!(tcx.sess.relocation_model(),
                    rustc_target::spec::RelocModel::Static | rustc_target::spec::RelocModel::Pie)
                && !matches!(tcx.sess.tls_model(), TlsModel::LocalExec | TlsModel::Emulated)
                && !crate::rustle_shared_output(tcx.crate_types())
            {
                module.rustle_static_tls()
            } else if crate::rustle_tlsdesc(&triple, tcx.sess.tls_model()) {
                module.rustle_tlsdesc()
            } else if crate::rustle_elf_tls_models(&triple) {
                match tcx.sess.tls_model() {
                    TlsModel::LocalDynamic if tcx.sess.target.arch == rustc_target::spec::Arch::X86_64 => module.rustle_local_dynamic(),
                    TlsModel::InitialExec => module.rustle_initial_exec(),
                    TlsModel::LocalExec => module.rustle_local_exec(),
                    _ => module,
                }
            } else {
                module
            }
        }"""))

source.with_name("cpu-presets.txt").write_bytes(Path(__file__).with_name("cpu-presets.txt").read_bytes())
# Use the pinned std detector, including its OS register-state checks.
text = """#![cfg_attr(target_arch = "x86_64", feature(
    apx_target_feature, avx10_target_feature, movrs_target_feature,
    x86_amx_intrinsics, xop_target_feature
))]
""" + text
manifest = tomllib.loads(source.parents[1].joinpath("Cargo.toml").read_text())
features = Path(__file__).with_suffix(".rs").read_text()
if manifest["dependencies"]["cranelift-codegen"]["version"] == "0.135.0":
    # Ohm exposes apxf via Rust cfg, but its selector predates has_apx.
    mapping = '    ("apxf", "has_apx"),\n'
    if features.count(mapping) != 1:
        raise SystemExit("Unexpected Cranelift APX mapping")
    features = features.replace(mapping, "")
source.write_text(text + "\n" + features
                  + "\n" + Path(__file__).with_name("native-features.rs").read_text())

# Use the far-data addressing path for all non-TLS symbols in medium
# code. Keep calls and jump tables in the ordinary small text segment.
base = source.with_name("base.rs")
anchor = "    fx.bcx.finalize(fx.module.target_config());"
body = base.read_text()
if body.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift function finalization")
base.write_text(body.replace(anchor, """    #[allow(rustc::bad_opt_access)]
    if tcx.sess.opts.cg.code_model == Some(rustc_target::spec::CodeModel::Medium)
        && tcx.sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu"
    {
        for (_, global) in fx.bcx.func.global_values.iter_mut() {
            if let cranelift_codegen::ir::GlobalValueData::Symbol { colocated, tls: false, .. } = global {
                *colocated = false;
            }
        }
    }
""" + anchor))
