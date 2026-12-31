"""Include separate GNU as output in standalone x86-64, AArch64 and RV64 ELF objects."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/driver/aot.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift object emission near {old[:64]!r}")
    text = text.replace(old, new)


replace("    global_asm_config: GlobalAsmConfig,",
        "    global_asm_config: GlobalAsmConfig,\n    merge_asm: bool,\n    objcopy: PathBuf,\n    cross_linker: Option<PathBuf>,\n    objdump: PathBuf,\n    unique_text: bool,\n    debug_compression: rustc_session::config::DebugInfoCompression,")
anchor = "    let global_asm_config = GlobalAsmConfig::new(tcx.sess);"
replace(anchor, anchor + """
    let target = tcx.sess.opts.target_triple.to_string();
    let rv64 = crate::rustle_linux_rv64(&target);
    let arm64 = crate::rustle_linux_arm64(&target);
    let cross_binutils = arm64 || rv64 || crate::toolchain::rustle_elf_binutils(&target);
    let asm_output = tcx.sess.opts.output_types.contains_key(&OutputType::Assembly);""")
replace(
    "        global_asm_config,",
    """        global_asm_config,
        objcopy: if cross_binutils {
            crate::toolchain::get_toolchain_binary(tcx.sess, "objcopy")
        } else {
            PathBuf::from("objcopy")
        },
        objdump: if cross_binutils {
            crate::toolchain::get_toolchain_binary(tcx.sess, "objdump")
        } else {
            PathBuf::from("objdump")
        },
        cross_linker: cross_binutils.then(|| crate::toolchain::get_toolchain_binary(tcx.sess, "ld.bfd")),
        unique_text: cross_binutils || crate::rustle_can_pad(tcx.sess)
            || tcx.sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.never),
        debug_compression: tcx.sess.opts.unstable_opts.debuginfo_compression,
        merge_asm: tcx.sess.target.binary_format == rustc_target::spec::BinaryFormat::Elf
            && (cross_binutils || tcx.sess.target.arch == rustc_target::spec::Arch::X86_64)
            && (tcx.sess.opts.output_types.contains_key(&OutputType::Object)
                || asm_output),""",
)
replace(
    """        compile_cgu(
            prof,
            dcx.handle(),""",
    """        let debug_compression = module.module_llvm.debug_compression;
        let unique_text = module.module_llvm.unique_text;
        let cross_linker = module.module_llvm.cross_linker.clone();
        let objdump = module.module_llvm.objdump.clone();
        let objcopy = module.module_llvm.objcopy.clone();
        let merge_asm = module.module_llvm.merge_asm;
        let mut compiled = match compile_cgu(
            prof,
            dcx.handle(),""",
)
replace(
    """            module.name,
            module.kind,
        )
        .unwrap_or_else(|err| dcx.handle().fatal(err))
    }

    fn serialize_module""",
    """            module.name.clone(),
            module.kind,
        ) {
            Ok(compiled) => compiled,
            Err(err) => return rustle_failed_module(shared_emitter, module.name, module.kind, err),
        };
        // rustc copies only the main object for --emit=obj. Fold assembly
        // into it before caching and don't link the second object again
        // when the caller also asks for --emit=link.
        if merge_asm && let Some(asm) = compiled.global_asm_object.take() {
            let object = compiled.object.as_ref().unwrap();
            let linker = cross_linker.as_deref().unwrap_or_else(|| std::path::Path::new("ld.bfd"));
            if let Err(err) = rustle_merge_asm(linker, object, &asm, cgcx.save_temps, unique_text) {
                return rustle_failed_module(shared_emitter, compiled.name, compiled.kind,
                    format!("merging assembly: {err}"));
            }
        }
        compiled
    }

    fn serialize_module""",
)
text += r'''
// The staged backend cannot unwind through every worker frame. Queue the
// diagnostic and return no artifacts. rustc drains its shared emitter and
// aborts before it publishes the compilation result.
fn rustle_failed_module(
    emitter: &SharedEmitter,
    name: String,
    kind: ModuleKind,
    message: String,
) -> CompiledModule {
    // The pinned driver aborts immediately when it receives an ordinary
    // diagnostic. Its assembly-error channel instead drains the workers
    // first, releasing outstanding incremental session borrows. A dummy
    // span reports a backend error without claiming a source location.
    emitter.inline_asm_error(rustc_codegen_ssa::back::write::InlineAsmError {
        lo: rustc_span::BytePos(0),
        hi: rustc_span::BytePos(0),
        level: rustc_errors::Level::Error,
        msg: message,
        source: None,
    });
    CompiledModule {
        name, kind, object: None, global_asm_object: None, dwarf_object: None,
        bytecode: None, assembly: None, llvm_ir: None,
    }
}

fn rustle_merge_asm(
    linker: &std::path::Path,
    object: &std::path::Path,
    asm: &std::path::Path,
    save_temps: bool,
    unique_text: bool,
) -> std::io::Result<()> {
    use std::{fs, io, path, process::Command};
    let object = path::absolute(object)?;
    let asm = path::absolute(asm)?;
    let merged = object.with_extension("merged.o");
    let mut linker = Command::new(linker);
    linker.arg("-r");
    if unique_text {
        // CLIF gives distinct per-function and per-static sections
        // the same names. Preserve those boundaries during ld -r so
        // the final link can discard individual functions, data and
        // associated SHF_LINK_ORDER records.
        for name in [".text", ".data", ".rodata", ".data.rel.ro", ".bss", ".tdata", ".tbss"] {
            linker.arg(format!("--unique={name}.subsection"));
        }
    }
    let status = linker
        .arg("-o")
        .arg(&merged)
        .arg(&object)
        .arg(&asm)
        .status()?;
    if !status.success() {
        let _ = fs::remove_file(&merged);
        return Err(io::Error::other(format!("ld.bfd -r exited with {status}")));
    }
    // A host relocatable link can reset EI_OSABI to ELFOSABI_NONE.
    // Preserve the target-specific header from the original CLIF object.
    // Leave a GNU extension selected by the linker on System V inputs.
    use std::io::{Read, Seek, SeekFrom, Write};
    let mut ident = [0u8; 16];
    fs::File::open(&object)?.read_exact(&mut ident)?;
    if ident[7] != 0 {
        let mut file = fs::OpenOptions::new().write(true).open(&merged)?;
        file.seek(SeekFrom::Start(7))?;
        file.write_all(&ident[7..9])?;
    }
    fs::rename(merged, object)?;
    if !save_temps {
        fs::remove_file(asm)?;
    }
    Ok(())
}
'''
source.write_text(text)

replace('        compiled\n    }\n\n    fn serialize_module', '''        // Match rustc's per-CGU LTO selection. Local ThinLTO runs
        // even on rlibs, unless the linker-plugin producer flag wins.
        let lto_asm = match cgcx.lto {
            rustc_session::config::Lto::ThinLocal => !cgcx.use_linker_plugin_lto,
            rustc_session::config::Lto::Thin | rustc_session::config::Lto::Fat =>
                !matches!(cgcx.crate_types.as_slice(), [rustc_structures::CrateType::Rlib]),
            _ => false,
        };
        if config.emit_asm && merge_asm && !lto_asm {
            let output = cgcx.output_filenames.temp_path_for_cgu(OutputType::Assembly, &compiled.name);
            if let Err(err) = rustle_emit_asm_with_dump(compiled.object.as_ref().unwrap(), &output, &objdump) {
                return rustle_failed_module(shared_emitter, compiled.name, compiled.kind,
                    format!("writing GNU assembly: {err}"));
            }
            compiled.assembly = Some(output);
        }
        // Emit GNU assembly first. Its section directives describe raw
        // bytes. GNU objcopy preserves ELF relocations while compressing
        // the linked DWARF sections on disk.
        use rustc_session::config::DebugInfoCompression;
        let option = match debug_compression {
            DebugInfoCompression::None => None,
            DebugInfoCompression::Zlib => Some("--compress-debug-sections=zlib"),
            DebugInfoCompression::Zstd => Some("--compress-debug-sections=zstd"),
        };
        if let Some(option) = option {
            for object in compiled.object.iter()
                .chain(compiled.global_asm_object.iter())
                .chain(compiled.dwarf_object.iter())
            {
                let result = std::path::absolute(object).and_then(|input| {
                    std::process::Command::new(&objcopy).arg(option).arg(input).status()
                });
                // Report failure through rustc's shared emitter. The driver
                // aborts before publishing or caching the incomplete output.
                let reason = match result {
                    Ok(status) if status.success() => continue,
                    Ok(status) => status.to_string(),
                    Err(err) => err.to_string(),
                };
                return rustle_failed_module(shared_emitter, compiled.name, compiled.kind,
                    format!("objcopy {option} failed: {reason}"));
            }
        }
        compiled
    }

    fn serialize_module''')
source.write_text(text + "\n" + Path(__file__).with_name("emit-asm.rs").read_text())

source = source.parent.parent / "lib.rs"
text = source.read_text()
replace("Cranelift version: {}", "Cranelift version: {} (rustle-dwarf-v1) (rustle-aarch64-dwarf-v1) (rustle-rv64-dwarf-v1) (rustle-aarch64-asm-v1) (rustle-rv64-asm-v1) (rustle-bare-bfd-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace(anchor, anchor + """
    if sess.opts.unstable_opts.debuginfo_compression != rustc_session::config::DebugInfoCompression::None
        && (jit || !(crate::rustle_named_elf(sess)
            || crate::rustle_rv64_pad(sess)
            || crate::toolchain::rustle_bare_binutils(&sess.opts.target_triple.to_string())))
    {
        sess.dcx().fatal("debug compression requires a supported Linux, bare-metal or NuttX ELF64 AOT target");
    }
""")
source.write_text(text)

# In daemon mode rustc's linker is the Rustle executable. It cannot be
# transformed into an assembler path by replacing "gcc" or "ld".
source = source.parent / "global_asm.rs"
text = source.read_text()
replace('assembler: crate::toolchain::get_toolchain_binary(sess, "as"),',
        '''assembler: if sess.target.arch == rustc_target::spec::Arch::X86_64
                && sess.target.os == rustc_target::spec::Os::Linux
                && std::env::var("RUSTLE_MIXED_LINK").as_deref() == Ok("1")
            {
                PathBuf::from("as")
            } else {
                crate::toolchain::get_toolchain_binary(sess, "as")
            },''')
source.write_text(text)

# Standalone output may need GNU binutils even without a final link.
# In a cross build the default Linux linker name "cc" would select host
# tools. Preserve explicit linker settings and the native toolchain.
toolchain = source.parent / "toolchain.rs"
text = toolchain.read_text()
anchor = "    let (mut linker, _linker_flavor) = linker_and_flavor(sess);"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected linker selection in Cranelift toolchain")
toolchain.write_text(text.replace(anchor, anchor + """
    // An explicit GNU BFD linker has a suffix which belongs to the
    // linker, not to the assembler or objcopy. Keep its directory.
    if rustle_elf_binutils(&sess.opts.target_triple.to_string())
        && let Some(prefix) = linker.file_name().and_then(|s| s.to_str())
            .and_then(|s| s.strip_suffix("ld.bfd"))
    {
        return linker.with_file_name(format!("{prefix}{tool}"));
    }
    // Fuchsia and bare-metal targets default to rust-lld. Deriving assembler and
    // objcopy paths from that name produces nonexistent tool names.
    if sess.opts.cg.linker.is_none() && rustle_elf_binutils(&sess.opts.target_triple.to_string()) {
        let prefix = match sess.target.arch {
            rustc_target::spec::Arch::AArch64 if !cfg!(target_arch = "aarch64") => "aarch64-linux-gnu-",
            rustc_target::spec::Arch::RiscV64 if !cfg!(target_arch = "riscv64") => "riscv64-linux-gnu-",
            _ => "",
        };
        return PathBuf::from(format!("{prefix}{tool}"));
    }
    if sess.opts.cg.linker.is_none() && linker == std::path::Path::new("cc") {
        let target = sess.opts.target_triple.to_string();
        if !cfg!(target_arch = "aarch64") && crate::rustle_linux_arm64(&target) {
            return PathBuf::from(format!("aarch64-linux-gnu-{tool}"));
        }
        if !cfg!(target_arch = "riscv64") && crate::rustle_linux_rv64(&target) {
            return PathBuf::from(format!("riscv64-linux-gnu-{tool}"));
        }
    }"""))
with toolchain.open("a") as out:
    out.write("""
// Select the same assembler for global assembly in archives and
// standalone objects. Keep the final Fuchsia system linker unchanged.
pub(crate) fn rustle_elf_binutils(target: &str) -> bool {
    target == "aarch64-unknown-fuchsia" || rustle_bare_binutils(target)
}

pub(crate) fn rustle_bare_binutils(target: &str) -> bool {
    matches!(target,
        "aarch64-unknown-none" | "aarch64-unknown-none-softfloat" | "aarch64-unknown-nuttx"
        | "aarch64v8r-unknown-none" | "aarch64v8r-unknown-none-softfloat"
        | "riscv64gc-unknown-none-elf" | "riscv64gc-unknown-nuttx-elf"
        | "riscv64im-unknown-none-elf" | "riscv64imac-unknown-none-elf"
        | "riscv64imac-unknown-nuttx-elf")
}
""")
