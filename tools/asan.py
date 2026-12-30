"""Stage outlined ASan and TSan memory checks on x86-64 Linux."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
lib = src / "lib.rs"
base = src / "base.rs"
text = lib.read_text()
source = base.read_text()
start = "        let system_lsan = "
end = "        for (requested, flag) in ["
anchor = "    *pool = fx.constants_cx.finalize(fx.tcx, &mut *fx.module);"
if text.count(start) != 1 or source.count(anchor) != 1:
    raise SystemExit("Unexpected CLIF sanitizer staging")
gate = text[text.index(start):text.index(end, text.index(start))]
# The built-in gnuasan target enables ADDRESS implicitly. Standalone
# objects import callbacks. Link steps require the explicit shared runtime.
address = """
        // Explicit links use GCC's dynamic TSan runtime. Standalone
        // objects only declare the runtime callbacks.
        let thread_object = sess.opts.output_types.contains_key(&OutputType::Object)
            && !sess.opts.output_types.contains_key(&OutputType::Exe);
        let system_tsan = matches!(sess.opts.target_triple.to_string().as_str(),
            "x86_64-unknown-linux-gnutsan" | "x86_64-unknown-linux-gnu")
            && sess.sanitizers() == rustc_target::spec::SanitizerSet::THREAD
            && (thread_object || (z.external_clangrt
                && z.pre_link_args == ["-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"]
                && !cg.target_feature.split(',').any(|f| f == "+crt-static")))
            && !sess.panic_strategy().unwinds()
            && z.sanitizer_ignorelist.is_empty() && z.sanitizer_recover.is_empty();
        let address_target = sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnuasan";
        let address_object = address_target
            && sess.opts.output_types.contains_key(&OutputType::Object)
            && !sess.opts.output_types.contains_key(&OutputType::Exe);
        let system_asan = sess.sanitizers() == rustc_target::spec::SanitizerSet::ADDRESS
            && (address_target || sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu")
            && (address_object || (z.external_clangrt
                && z.pre_link_args == ["-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state"]))
            && !cg.target_feature.split(',').any(|f| f == "+crt-static");
"""
text = text.replace(gate, gate + address)
if text.count("!system_lsan,") != 1:
    raise SystemExit("Unexpected sanitizer selection gate")
text = text.replace("!system_lsan,", "!system_lsan && !system_asan && !system_tsan,")
text = text.replace("(system_lsan && !z.sanitizer_", "((system_asan || system_lsan) && !z.sanitizer_")
recover = "(system_asan || system_lsan) && !z.sanitizer_recover.is_empty()"
if text.count(recover) != 1:
    raise SystemExit("Unexpected sanitizer recovery gate")
text = text.replace(recover, recover + " && !(system_asan && z.sanitizer_recover == rustc_target::spec::SanitizerSet::ADDRESS)")
text = text.replace("System LeakSanitizer requires", "System sanitizer requires")
leak = "        if tcx.sess.sanitizers() == rustc_target::spec::SanitizerSet::LEAK"
if text.count(leak) != 1:
    raise SystemExit("Unexpected sanitizer output gate")
text = text.replace(leak, """
        if tcx.sess.sanitizers() == rustc_target::spec::SanitizerSet::THREAD
            && (self.config.as_ref().unwrap().jit_mode
                || (tcx.sess.opts.output_types.contains_key(&rustc_session::config::OutputType::Exe)
                    && (tcx.crate_types() != [rustc_structures::CrateType::Executable]
                        || tcx.sess.crt_static(None))))
        {
            tcx.dcx().fatal("ThreadSanitizer requires an AOT object or a dynamically linked executable");
        }
""" + leak)
lib.write_text(text.replace("(rustle-lsan-v1)", "(rustle-lsan-v1) (rustle-asan-access-v1)"))
source = source.replace(anchor, anchor + """
    if tcx.sess.sanitizers().contains(rustc_target::spec::SanitizerSet::ADDRESS)
        && !tcx.codegen_instance_attrs(instance.def).sanitizers.disabled
            .contains(rustc_target::spec::SanitizerSet::ADDRESS)
    {
        let recover = tcx.sess.opts.unstable_opts.sanitizer_recover.contains(rustc_target::spec::SanitizerSet::ADDRESS);
        rustle_memory_checks(tcx, module, &mut func, recover, false);
    }
    if tcx.sess.sanitizers().contains(rustc_target::spec::SanitizerSet::THREAD)
        && !tcx.codegen_instance_attrs(instance.def).sanitizers.disabled
            .contains(rustc_target::spec::SanitizerSet::THREAD)
    {
        if !inline_asm.is_empty() {
            tcx.dcx().fatal("Rustle ThreadSanitizer does not support inline assembly");
        }
        rustle_memory_checks(tcx, module, &mut func, false, true);
    }
""")
base.write_text(source + "\n" + Path(__file__).with_suffix(".rs").read_text())

# Retain initialization and an ABI check in each instrumented object, even
# when this codegen unit has no explicit loads or stores. Both runtime
# entrypoints are idempotent and use the platform C convention.
driver = src / "driver/aot.rs"
text = driver.read_text()
anchor = "    super::predefine_mono_items(tcx, &mut module.module, &mono_items);"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected AOT sanitizer staging")
driver.write_text(text.replace(anchor, anchor + """
    let tsan = tcx.sess.sanitizers().contains(rustc_target::spec::SanitizerSet::THREAD);
    if tsan || tcx.sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnuasan"
        && tcx.sess.sanitizers().contains(rustc_target::spec::SanitizerSet::ADDRESS)
    {
        use cranelift_module::{DataDescription, Linkage, Module};
        let m = &mut module.module;
        let mut init = DataDescription::new();
        init.set_custom_section(".init_array.00001");
        init.set_align(8);
        init.set_used(true);
        init.define(vec![0; if tsan { 8 } else { 16 }].into_boxed_slice());
        let sig = m.make_signature();
        let hooks: &[(u32, &str)] = if tsan {
            &[(0, "__tsan_init")]
        } else {
            &[(0, "__asan_init"), (8, "__asan_version_mismatch_check_v8")]
        };
        for &(offset, name) in hooks {
            let id = m.declare_function(name, Linkage::Import, &sig)
                .unwrap_or_else(|_| tcx.dcx().fatal("incompatible sanitizer runtime symbol"));
            let func = m.declare_func_in_data(id, &mut init);
            init.write_function_addr(offset, func);
        }
        let id = m.declare_anonymous_data(true, false).unwrap();
        m.define_data(id, &init).unwrap();
    }
"""))


# Keep atomic orderings available by handling these before CLIF lowering.
intrinsics = src / "intrinsics/mod.rs"
text = intrinsics.read_text()
anchor = '        _ if intrinsic.as_str().starts_with("atomic_fence") => {'
if text.count(anchor) != 1:
    raise SystemExit("Unexpected sanitizer intrinsic dispatch")
text = text.replace(anchor, """        _ if intrinsic.as_str().starts_with("atomic_")
            && fx.tcx.sess.sanitizers().contains(rustc_target::spec::SanitizerSet::THREAD) => {
            rustle_tsan_atomic(fx, intrinsic, instance, args, ret);
        }
""" + anchor)
intrinsics.write_text(text + "\n" + Path(__file__).with_name("tsan-atomics.rs").read_text())
