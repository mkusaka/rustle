"""ELF x86-64, AArch64 and RV64 CLIF link-time optimization on the pinned rustc driver."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(name, old, new):
    path = src / name
    s = path.read_text()
    if s.count(old) != 1:
        raise SystemExit(f"Unexpected LTO anchor {name}: {old}")
    path.write_text(s.replace(old, new))


def splice(name, first, last, text):
    p = src / name
    s = p.read_text()
    start = s.index(first)
    end = s.index(last, start)
    p.write_text(s[:start] + text + s[end:])


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-z-output-v1) (rustle-split-output-v1) (rustle-asm-lto-v1) (rustle-obj-lto-v1) (rustle-mixed-rlib-v1) (rustle-rlib-lto-v1) (rustle-worker-errors-v1) (rustle-thin-local-v1) (rustle-proc-lto-v1) (rustle-dylib-lto-v1) (rustle-lto-ffi-v1) (rustle-lto-inc-v1) (rustle-lto-v1) (rustle-aarch64-lto-v1) (rustle-rv64-lto-v1)")
replace("lib.rs", '#[cfg(feature = "jit")]\nextern crate rustc_structures;', 'extern crate rustc_structures;')
splice("lib.rs", "        match (sess.target.requires_lto,", "        if sess.opts.cg.instrument_coverage()", """
        let lto = !matches!(sess.early_lto(), LtoCli::Unspecified | LtoCli::No);
        let producer = sess.opts.cg.linker_plugin_lto.enabled();
        // EarlySession needs the explicit flag to construct Session::lto.
        #[allow(rustc::bad_opt_access)]
        let rustle_local_thin = sess.opts.unstable_opts.thinlto == Some(true);
        // The pinned driver forces local ThinLTO off for some single-unit
        // outputs. Only warn about an explicit request without a -Clto override.
        #[allow(rustc::bad_opt_access)]
        let forced_off = sess.opts.cli_forced_local_thinlto_off;
        if rustle_local_thin && matches!(sess.early_lto(), LtoCli::Unspecified)
            && forced_off && (sess.opts.output_types.contains_key(&OutputType::Object)
                || sess.opts.output_types.contains_key(&OutputType::Assembly))
        {
            sess.dcx().warn("rustc disabled local ThinLTO for this output. Use -Ccodegen-units=2 or higher and avoid -o");
        }
        if (sess.target.requires_lto && !rustle_platform_probe(sess))
            || (lto || producer || rustle_local_thin)
            && !crate::toolchain::rustle_bare_binutils(&sess.opts.target_triple.to_string())
            && !matches!(sess.opts.target_triple.to_string().as_str(),
                "x86_64-unknown-linux-gnu"
                    | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                    | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl") {
            sess.dcx().fatal("CLIF LTO requires x86-64 GNU/Linux, AArch64 or RV64GC Linux with GNU or musl, or supported AArch64 and RV64 bare-metal and NuttX targets");
        }

""")
replace("lib.rs","thin_lto_supported: false,", "thin_lto_supported: matches!(sess.early_lto(), LtoCli::Thin) || rustle_local_thin,")
replace("lib.rs", '            (z.thinlto == Some(true), "-Zthinlto"),\n', '')
replace("lib.rs", '            (z.dylib_lto, "-Zdylib-lto"),\n', '')
replace("lib.rs", '(cg.linker_plugin_lto.enabled(), "-Clinker-plugin-lto"),', '''(cg.linker_plugin_lto.enabled() && !(
                matches!(cg.linker_plugin_lto, rustc_session::config::LinkerPluginLto::LinkerPluginAuto)
                && sess.opts.output_types.contains_key(&OutputType::Exe)
            ), "-Clinker-plugin-lto"),''')
anchor = '        info!("codegen crate {}", tcx.crate_name(LOCAL_CRATE));'
replace("lib.rs", anchor, anchor + """
        if tcx.sess.opts.cg.linker_plugin_lto.enabled()
            && !matches!(tcx.crate_types(), [rustc_structures::CrateType::Rlib])
        {
            tcx.dcx().fatal("-Clinker-plugin-lto is only supported for Rustle rlibs");
        }
        // Rustc selects the statically linked rlibs for each LTO link.
        // A standalone rlib has no final link. rustc defers graph LTO
        // here even if RUSTFLAGS adds -Clto to Cargo's producer flags.
        let rlib = matches!(tcx.crate_types(), [rustc_structures::CrateType::Rlib]);
        let dynamic_lto = tcx.sess.opts.unstable_opts.dylib_lto
            && matches!(tcx.crate_types(), [rustc_structures::CrateType::Dylib
                | rustc_structures::CrateType::ProcMacro]);
        let standalone = tcx.sess.opts.output_types.contains_key(&rustc_session::config::OutputType::Object)
            || tcx.sess.opts.output_types.contains_key(&rustc_session::config::OutputType::Assembly);
        let graph_lto = matches!(tcx.sess.lto(), rustc_session::config::Lto::Thin | rustc_session::config::Lto::Fat);
        if graph_lto
            && (!(rlib || dynamic_lto || tcx.crate_types().iter().all(|ty| matches!(ty,
                rustc_structures::CrateType::Executable | rustc_structures::CrateType::Cdylib | rustc_structures::CrateType::StaticLib)))
                || !(standalone || tcx.sess.opts.output_types.contains_key(&rustc_session::config::OutputType::Exe))
                || self.config.as_ref().unwrap().jit_mode)
        {
            tcx.dcx().fatal("CLIF LTO requires a bin, rlib, cdylib, staticlib or an explicit -Zdylib-lto link");
        }
""")
replace("base.rs", "    func: Function,\n    clif_comments:", "    pub(crate) func: Function,\n    clif_comments:")
aot = "driver/aot.rs"
replace(aot, "use std::convert::Infallible;", "pub(crate) mod lto;")
replace(aot, "    global_asm: String,", "    global_asm: String,\n    summaries: Vec<u8>,\n    fat_slot: Option<(usize, String)>,\n    split_session: Option<usize>,")
replace(aot, "        global_asm,\n    }", "        global_asm,\n        summaries: Vec::new(),\n        fat_slot: lto::FatScope::slot(tcx.sess, cgu_name),\n        split_session: lto::FatScope::split_key(tcx.sess),\n    }")
anchor = "    for (mono_item, item_data) in mono_items {"
replace(aot, anchor, """    // Cargo omits both graph LTO and linker-plugin flags for mixed
    // outputs. Preserve the rlib's leaves for later static consumers.
    // The companion library still links normally.
    let summarize = tcx.sess.opts.cg.linker_plugin_lto.enabled()
        || tcx.sess.lto() != rustc_session::config::Lto::No
        || (tcx.crate_types().len() > 1
            && tcx.crate_types().contains(&rustc_structures::CrateType::Rlib)
            && tcx.sess.opts.output_types.contains_key(&OutputType::Exe)
            && tcx.sess.opts.optimize != rustc_session::config::OptLevel::No
            && (crate::toolchain::rustle_bare_binutils(&tcx.sess.opts.target_triple.to_string())
                || matches!(tcx.sess.opts.target_triple.to_string().as_str(),
                "x86_64-unknown-linux-gnu"
                    | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                    | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl")));
""" + anchor)
anchor = "                module.codegened_functions.push(codegened_function);"
replace(aot, anchor, """                if summarize
                    && item_data.linkage == RLinkage::External
                    && !matches!(attrs.inline, rustc_attr_ir::InlineAttr::Never)
                    && attrs.link_section.is_none() && attrs.patchable_function_entry.is_none()
                    && attrs.target_features.is_empty()
                    && tcx.sess.opts.unstable_opts.patchable_function_entry == Default::default()
                    && tcx.sess.opts.unstable_opts.instrument_xray.is_none()
                    && tcx.sess.opts.unstable_opts.autodiff.is_empty()
                    && matches!(tcx.sess.opts.unstable_opts.instrument_mcount, rustc_session::config::InstrumentMcount::Disabled)
                {
                    lto::record(&mut module, &codegened_function);
                }
""" + anchor)
anchor = "    producer_str: &str,"
replace(aot, anchor, anchor + "\n    summaries: &[u8],")
anchor = "            &aot_module.producer,"
replace(aot, anchor, anchor + "\n            &aot_module.summaries,")
anchor = "    let (mut product, entry_pads) = module.finish();"
replace(aot, anchor, anchor + """
    for (name, data) in lto::sections(summaries) {
        if data.is_empty() {
            continue;
        }
        let id = product.object.add_section(Vec::new(), name.to_vec(), object::SectionKind::Other);
        product.object.section_mut(id).flags = object::SectionFlags::Elf {
            sh_flags: object::elf::SHF_EXCLUDE, sh_type: object::elf::SHT_PROGBITS,
        };
        product.object.set_section_data(id, data, 1);
    }""")
replace(aot, "type ModuleBuffer = Infallible;", "type ModuleBuffer = lto::Buffer;")
replace(aot, "type ThinData = Infallible;", "type ThinData = lto::Index;")
for method, body in [
    ("optimize_and_codegen_fat_lto", "lto::fat(_sess, _cgcx, _shared_emitter, _exported_symbols_for_lto, _each_linked_rlib_for_lto, _modules)"),
    ("run_thin_lto", "lto::thin(_cgcx, _dcx, _exported_symbols_for_lto, _each_linked_rlib_for_lto, _modules)"),
    ("optimize_and_codegen_thin", "lto::emit_thin(_cgcx, _prof, _shared_emitter, _thin)"),
    ("serialize_module", "lto::Buffer::new(_module)"),
]:
    text = (src/aot).read_text()
    s = text.index('    fn ' + method + '(')
    old = text[s:text.index('    }', s)]
    replace(aot, old, old.replace('unreachable!()',body))

(src/"driver/aot").mkdir(exist_ok=True)
(src/"driver/aot/lto.rs").write_text(Path(__file__).with_suffix(".rs").read_text())

# Retain full local modules only until the matching session finishes.
replace("lib.rs", "            Box::new(rustc_codegen_ssa::base::codegen_crate(driver::aot::AotDriver, tcx))",
        """            let pending = driver::aot::lto::FatScope::begin(tcx.sess);
            Box::new((rustc_codegen_ssa::base::codegen_crate(driver::aot::AotDriver, tcx), pending))""")
splice("lib.rs", "        ongoing_codegen\n            .downcast", "    }\n}", """
        type Job = rustc_codegen_ssa::back::write::OngoingCodegen<driver::aot::AotDriver>;
        let (job, pending) = *ongoing_codegen
            .downcast::<(Job, Option<driver::aot::lto::FatScope>)>()
            .unwrap();
        let mut result = job.join(sess, incr_comp_session, crate_info);
        if let Some(pending) = pending {
            pending.finish(sess, &mut result.0.modules);
        }
        // Preserve rustc query caching but never publish reusable object
        // work products. Summaries cannot reconstruct a complete CGU.
        if sess.opts.incremental.is_some()
            && sess.lto() != rustc_session::config::Lto::No {
            return (result.0, WorkProductMap::default());
        }
        result
""")
