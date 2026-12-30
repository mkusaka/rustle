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
            arm64_extensions: {
                let mut directives = String::new();
                if sess.target.arch == rustc_target::spec::Arch::AArch64 {
                    // GAS defaults to the baseline ISA. Mirror only the extensions
                    // enabled by this compiler, including per-CPU defaults.
                    for name in ["aes", "sha2", "sha3", "crc", "rdm", "lse", "fp16", "dotprod", "i8mm"] {
                        if sess.internal_target_features.contains(&rustc_span::Symbol::intern(name)) {
                            writeln!(directives, ".arch_extension {name}").unwrap();
                        }
                    }
                }
                directives
            },
            elf_stack_note: (sess.target.arch == rustc_target::spec::Arch::X86_64
                || sess.opts.target_triple.to_string() == "aarch64-unknown-linux-gnu")
                && sess.target.binary_format == rustc_target::spec::BinaryFormat::Elf,
""" + text[end:]
text = text.replace("    target: String,\n", "    arm64: bool,\n    arm64_extensions: String,\n    elf_stack_note: bool,\n")
# The ordinary Cranelift object already declares a non-executable stack.
# GNU as writes a separate object. Let GAS check the actual section symbol
# after macros and conditionals, preserving a user-requested executable stack.
anchor = "    // Assemble `global_asm`"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected GNU assembly input")
text = text.replace(anchor, r'''    global_asm.insert_str(0, &config.arm64_extensions);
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

# A function-local extension must not disable a module-wide feature when
# the wrapper restores the ISA for subsequent asm blocks.
path = src / "inline_asm.rs"
text = path.read_text()
anchor = "if feature.name == sym::neon {"
if text.count(anchor) != 2:
    raise SystemExit("Unexpected AArch64 asm feature guards")
path.write_text(text.replace(anchor, """if feature.name == sym::neon
                    || self.tcx.sess.internal_target_features.contains(&feature.name)
                {"""))
