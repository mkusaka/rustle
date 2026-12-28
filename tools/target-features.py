"""Keep x86-64 Rust cfg and Cranelift ISA flags in sync."""
import sys
from pathlib import Path

source = Path(sys.argv[1]) / "src/lib.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit("Unexpected Cranelift target configuration")
    text = text.replace(old, new)


replace("        // FIXME return the actually used target features. this is necessary for #[cfg(target_feature)]\n", "")
replace("            internal_target_features: UnordSet::from_iter(target_features),", """
            internal_target_features: if sess.target.arch == Arch::X86_64 && sess.target.os == Os::Linux {
                let base = rustle_base_features(sess);
                rustc_codegen_ssa::target_features::internal_target_features::<0>(
                    sess,
                    |_| Default::default(),
                    |name| target_features.contains(&Symbol::intern(name)) || base.contains(&name),
                )
            } else {
                UnordSet::from_iter(target_features)
            },""")
replace("    let isa_builder = match sess.opts.cg.target_cpu.as_deref() {",
        "    let mut isa_builder = match sess.opts.cg.target_cpu.as_deref() {")
replace("    match isa_builder.finish(flags) {", """
    if sess.target.arch == Arch::X86_64 && sess.target.os == Os::Linux {
        for &(rust, flag) in RUSTLE_X86_FLAGS {
            let enabled = sess.internal_target_features.contains(&Symbol::intern(rust));
            isa_builder.set(flag, if enabled { "true" } else { "false" }).unwrap();
        }
    }
    match isa_builder.finish(flags) {""")
# A preset unavailable to the CLIF selector can still describe the
# supported cfg and mapped ISA flags. Keep rejecting unknown names.
replace("            if builder.enable(value).is_err() {", """
            if builder.enable(value).is_err()
                && !(sess.target.arch == Arch::X86_64 && sess.target.os == Os::Linux
                     && rustle_cpu_preset(value).is_some()) {""")
replace("    fn print_version(&self) {", """
    fn print(&self, req: &rustc_session::config::PrintRequest, out: &mut String, sess: &Session) {
        if sess.target.arch == Arch::X86_64 && sess.target.os == Os::Linux {
            let jit = self.config.as_ref().is_some_and(|config| config.jit_mode);
            rustle_print_target(req, out, sess, jit);
        }
    }

    fn print_version(&self) {""")
source.with_name("cpu-presets.txt").write_bytes(Path(__file__).with_name("cpu-presets.txt").read_bytes())
# Use the pinned std detector, including its OS register-state checks.
text = """#![cfg_attr(target_arch = "x86_64", feature(
    apx_target_feature, avx10_target_feature, movrs_target_feature,
    x86_amx_intrinsics, xop_target_feature
))]
""" + text
source.write_text(text + "\n" + Path(__file__).with_suffix(".rs").read_text()
                  + "\n" + Path(__file__).with_name("native-features.rs").read_text())
