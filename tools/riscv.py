"""Use rustc's RISC-V feature closure and require Cranelift's RV64G ABI."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def inject(path, anchor, replacement):
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected RISC-V staging anchor in " + path.name)
    path.write_text(text.replace(anchor, replacement))


lib = src / "lib.rs"
(src / "riscv64-presets.txt").write_bytes(Path(__file__).with_name("riscv64-presets.txt").read_bytes())
anchor = "                rustle_target_features(sess, &target_features)"
inject(lib, anchor, anchor + """
            } else if sess.target.arch == Arch::RiscV64 {
                // The backend passes floating-point arguments in fa0..fa7.
                // Changing ELF flags cannot implement a soft-float call ABI.
                if sess.target.llvm_abiname != rustc_target::spec::LlvmAbi::Lp64d {
                    sess.dcx().fatal("Rustle RISC-V requires the LP64D calling convention");
                }
                let selected = sess.opts.cg.target_cpu.as_deref().unwrap_or("generic-rv64");
                let cpu = if selected == "native" { "" } else {
                    include_str!("riscv64-presets.txt").lines().find_map(|line| {
                        let (names, flags) = line.split_once(": ")?;
                        names.split_ascii_whitespace().any(|name| name == selected).then_some(flags)
                    }).unwrap_or_else(|| sess.dcx().fatal(format!("unsupported RV64 target CPU {selected}")))
                };
                let features = rustc_codegen_ssa::target_features::internal_target_features::<0>(
                    sess,
                    |_| Default::default(),
                    |name| {
                        for flag in sess.target.features.split(',').rev() {
                            if flag.strip_prefix('+') == Some(name) { return true; }
                            if flag.strip_prefix('-') == Some(name) { return false; }
                        }
                        cpu.split_ascii_whitespace().any(|f| f == name)
                    },
                );
                for name in ["m", "a", "f", "d"] {
                    if !features.contains(&Symbol::intern(name)) {
                        sess.dcx().fatal(format!("Rustle RV64G requires target feature {name}"));
                    }
                }
                features""")
anchor = "    match isa_builder.finish(flags) {"
inject(lib, anchor, """
    if sess.target.arch == Arch::RiscV64 {
        // C implies Zca and, with D, compressed floating-point loads/stores.
        // Disabling C alone can leave the Zca integer subset enabled.
        for rust in ["zca", "c", "zba", "zbb", "zbc", "zbkb", "zbs", "zcb", "zfa", "zfh", "zfhmin", "zicond"] {
            let flag = &format!("has_{}", if rust == "c" { "zcd" } else { rust });
            let enabled = sess.internal_target_features.contains(&Symbol::intern(rust));
            isa_builder.set(flag, if enabled { "true" } else { "false" }).unwrap();
        }
    }
""" + anchor)

anchor = "        let mut product = self.module.finish();"
inject(src / "unwind_module.rs", anchor, """
        // cranelift-object requires both Zca and Zcd to mark RVC, but Zca
        // alone already emits 16-bit instructions. Preserve all ABI flags.
        let rvc = matches!(self.module.isa().triple().architecture,
            target_lexicon::Architecture::Riscv64(_))
            && self.module.isa().isa_flags().iter()
                .any(|f| f.name == "has_zca" && f.as_bool() == Some(true));
""" + anchor + """
        if rvc && let cranelift_object::object::FileFlags::Elf { e_flags, .. } = &mut product.object.flags {
            *e_flags |= cranelift_object::object::elf::EF_RISCV_RVC;
        }""")
