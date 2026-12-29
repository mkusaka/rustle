"""Enable native training and profile-based block layout."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def change(name, old, new):
    file = src / name
    s = file.read_text()
    if s.count(old) != 1:
        raise SystemExit(f"Unexpected native PGO anchor in {name}")
    file.write_text(s.replace(old, new))

change("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-pgo-v1)")
for flag, check in [("generate", "cg.profile_generate.enabled()"), ("use", "cg.profile_use.is_some()")]:
    change("lib.rs", f'({check}, "-Cprofile-{flag}"),',
           f'({check} && (!z.no_profiler_runtime || sess.opts.incremental.is_some() || '
           f'sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu"), "-Cprofile-{flag}"),')
anchor = "    let mut constant_pool = crate::constant::Pool::default();"
change("driver/aot.rs", anchor,
       anchor + "\n    let profile = crate::base::NativeProfile::load(tcx, &mut module.module);")
anchor = "    crate::main_shim::maybe_create_entry_wrapper("
change("driver/aot.rs", anchor, "    profile.emit_report();\n" + anchor)
for name, arg, extra in [("driver/aot.rs", "                    &mut constant_pool,", "&profile"),
                         ("driver/jit.rs", "            &mut crate::constant::Pool::default(),", "&Default::default()"),
                         ("base.rs", "    pool: &mut crate::constant::Pool,", "profile: &NativeProfile")]:
    change(name, arg, arg + "\n    " + extra + ",")
change("base.rs", "codegen_fn_body(&mut fx, start_block)", "codegen_fn_body(&mut fx, start_block, profile)")
change("base.rs", "start_block: Block) {\n    let arg_uninhabited", "start_block: Block, profile: &NativeProfile) {\n    let arg_uninhabited")
anchor = "    let reachable_blocks = traversal::mono_reachable_as_bitset(fx.mir, fx.tcx, fx.instance);"
change("base.rs", anchor, anchor + """
    let generate = fx.tcx.sess.opts.cg.profile_generate.enabled();
    let report = profile.report.as_ref().filter(|_| fx.instance.def_id().is_local());
    let key = (generate || !profile.cold.is_empty() || report.is_some()).then(|| profile_key(fx));
    if let (Some(report), Some(key)) = (report, key) {
        report.local.set(report.local.get() + 1);
        if report.trained.contains_key(&key) {
            report.matched.set(report.matched.get() + 1);
        }
    }""")
anchor = "        fx.bcx.ins().nop();\n        for stmt"
change("base.rs", anchor, """        if let Some(key) = key {
            let index = bb.index() as u64;
            if generate {
                profile_counter(fx, key, index);
            } else if !bb_data.is_cleanup && profile.cold.contains(&(key, index)) {
                fx.bcx.set_cold_block(block);
                if let Some(report) = report {
                    report.cold_blocks.set(report.cold_blocks.get() + 1);
                }
            }
        }
""" + anchor)
with (src / "base.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_suffix(".rs").read_text())
