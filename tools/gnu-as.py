"""Make GNU assembly unconditional in the pinned Cranelift source."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
path = src / "global_asm.rs"
text = path.read_text()
start = text.index('    if option_env!("CG_CLIF_FORCE_GNU_AS").is_some() {')
fallback = text.index('    } else {\n        // Escape { and }', start)
end = text.index('\n    Ok(())', fallback)
if text[fallback:end].count('"-Zcodegen-backend=llvm"') != 1:
    raise SystemExit("Unexpected Cranelift assembler fallback")
body = text[text.index("\n", start) + 1:fallback]
text = text[:start] + "".join(line[4:] for line in body.splitlines(True)) + text[end:]
start = text.index("            target: match &sess.opts.target_triple {")
end = text.index("            },\n", start) + len("            },\n")
text = text[:start] + """            arm64: sess.target.arch == rustc_target::spec::Arch::AArch64,
            assembler_args: match sess.opts.target_triple.to_string().as_str() {
                "riscv64gc-unknown-none-elf" | "riscv64gc-unknown-nuttx-elf" =>
                    &["-march=rv64gc", "-mabi=lp64d"],
                "riscv64im-unknown-none-elf" => &["-march=rv64im", "-mabi=lp64"],
                "riscv64imac-unknown-none-elf" | "riscv64imac-unknown-nuttx-elf" =>
                    &["-march=rv64imac", "-mabi=lp64"],
                _ => &[],
            },
            arch_extensions: {
                let mut directives = String::new();
                if sess.target.arch == rustc_target::spec::Arch::AArch64 {
                    // GAS defaults to the baseline ISA. Mirror only the extensions
                    // enabled by this compiler, including per-CPU defaults.
                    for name in ["aes", "sha2", "sha3", "crc", "rdm", "lse", "fp16", "dotprod", "i8mm", "fcma", "frintts", "fhm", "jsconv", "faminmax", "bf16", "lut", "fp8", "rand", "mte"] {
                        if sess.internal_target_features.contains(&rustc_span::Symbol::intern(name)) {
                            let name = match name { "fhm" => "fp16fml", "jsconv" => "jscvt", "rand" => "rng", "mte" => "memtag", other => other };
                            writeln!(directives, ".arch_extension {name}").unwrap();
                        }
                    }
                }
                if sess.target.arch == rustc_target::spec::Arch::RiscV64 {
                    for &name in RUSTLE_RV64_ASM_EXTENSIONS {
                        if sess.internal_target_features.contains(&rustc_span::Symbol::intern(name)) {
                            writeln!(directives, ".option arch, +{name}").unwrap();
                        }
                    }
                }
                directives
            },
            elf_stack_note: (sess.target.arch == rustc_target::spec::Arch::X86_64
                || sess.opts.target_triple.to_string() == "aarch64-unknown-linux-gnu")
                && sess.target.binary_format == rustc_target::spec::BinaryFormat::Elf,
""" + text[end:]
text = text.replace("    target: String,\n", "    arm64: bool,\n    assembler_args: &'static [&'static str],\n    arch_extensions: String,\n    elf_stack_note: bool,\n")
for anchor, replacement in (
    ("Command::new(&config.assembler)", "Command::new(&config.assembler)\n        .args(config.assembler_args)"),
    ('.expect("Failed to spawn `as`.");',
     '.map_err(|err| format!("could not start assembler {}: {err}", config.assembler.display()))?;'),
):
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected GNU assembler invocation")
    text = text.replace(anchor, replacement)

# The ordinary Cranelift object already declares a non-executable stack.
# GNU as writes a separate object. Let GAS check the actual section symbol
# after macros and conditionals, preserving a user-requested executable stack.
anchor = "    // Assemble `global_asm`"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected GNU assembly input")
text = text.replace(anchor, r'''    global_asm.insert_str(0, &config.arch_extensions);
    if config.arm64 && global_asm.contains(".arch_extension dit") {
        global_asm = rustle_gnu_dit(&global_asm);
    }
    if config.elf_stack_note {
        global_asm.push_str(
            ".ifndef \".note.GNU-stack\"\n.section .note.GNU-stack,\"\",@progbits\n.endif\n",
        );
    }

''' + anchor)
if "codegen-backend=llvm" in text or "config.target" in text:
    raise SystemExit("Unexpected assembler target dependency")
path.write_text(text + "\n" + Path(__file__).with_name("gnu-dit.rs").read_text())
path = src / "lib.rs"
text = path.read_text()
if text.count("Cranelift version: {}") != 1:
    raise SystemExit("Unexpected backend version declaration")
path.write_text(text.replace("Cranelift version: {}", "Cranelift version: {} (rustle-gnu-as-v1)"))

with (src / "global_asm.rs").open("a") as out:
    out.write("""
pub(crate) const RUSTLE_RV64_ASM_EXTENSIONS: &[&str] = &[
    "zba", "zbb", "zbc", "zbkb", "zbkc", "zbkx", "zbs", "zcb", "zfa", "zfh", "zfhmin", "zicond",
    "zknd", "zkne", "zknh", "zksed", "zksh",
    "zicbom", "zicbop", "zicboz", "zihintntl", "zihintpause",
    "zve32x", "zve64x", "zve32f", "zve64f", "zve64d", "v",
];
""")

path = src / "inline_asm.rs"
text = path.read_text()
# Scope function-specific RISC-V extensions to the template. A subsequent
# function in the same assembly unit must still obey the module ISA.
before = "        // The actual inline asm"
after = "\n" + r"        generated_asm.push('\n');"
if text.count(before) != 1 or text.count(after) != 1:
    raise SystemExit("Unexpected RISC-V inline asm feature guards")
text = text.replace(before, r"""        let mut restore_rv64 = false;
        if self.arch == InlineAsmArch::RiscV64 {
            let features = self.tcx.asm_target_features(self.enclosing_def_id);
            for &name in crate::global_asm::RUSTLE_RV64_ASM_EXTENSIONS {
                let feature = rustc_span::Symbol::intern(name);
                if features.contains(&feature)
                    && !self.tcx.sess.internal_target_features.contains(&feature)
                {
                    if !restore_rv64 {
                        generated_asm.push_str(".option push\n");
                        restore_rv64 = true;
                    }
                    writeln!(generated_asm, ".option arch, +{name}").unwrap();
                }
            }
        }
""" + before)
text = text.replace(after, after + r"""
        if restore_rv64 {
            generated_asm.push_str(".option pop\n");
        }""")

# A function-local extension must not disable a module-wide feature when
# the wrapper restores the ISA for subsequent asm blocks.
# The Rust target feature and the GNU assembler extension differ in name.
for directive in (".arch_extension {}", ".arch_extension no{}"):
    old = f'"{directive}", feature.name'
    if text.count(old) != 1:
        raise SystemExit("Unexpected AArch64 assembly extension")
    text = text.replace(old, f'"{directive}", ' + 'match feature.name.as_str() { "fhm" => "fp16fml", "jsconv" => "jscvt", "rand" => "rng", "mte" => "memtag", other => other }')
anchor = "if feature.name == sym::neon {"
if text.count(anchor) != 2:
    raise SystemExit("Unexpected AArch64 asm feature guards")
path.write_text(text.replace(anchor, """if feature.name == sym::neon
                    || self.tcx.sess.internal_target_features.contains(&feature.name)
                {"""))
