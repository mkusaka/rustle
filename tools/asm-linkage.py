"""Resolve CGU-local Rust symbols referenced from separate GNU as objects."""
import sys
from pathlib import Path

source = Path(sys.argv[1]) / "src/driver/aot.rs"
text = source.read_text()
anchor = "    if product.object.format() == cranelift_object::object::BinaryFormat::Elf {"
if text.count(anchor) != 1 or "rustle_asm_aliases" in text:
    raise SystemExit("Unexpected Cranelift ELF emitter")
hook = """
        if let Some(path) = global_asm_object.as_deref() {
            rustle_asm_aliases(&mut product.object, path, objcopy, &name)?;
        }"""
for arg, extra in (
    ("    global_asm_object: Option<PathBuf>,", "    objcopy: &std::path::Path,"),
    ("            global_asm_object_file,", "            &aot_module.objcopy,"),
):
    if text.count(arg) != 1:
        raise SystemExit("Unexpected Cranelift assembly object arguments")
    text = text.replace(arg, arg + "\n" + extra)
source.write_text(text.replace(anchor, anchor + hook) + "\n" + Path(__file__).with_suffix(".rs").read_text())

# Windows ARM64 cross builds have neither a native assembler named
# link.exe nor an ELF-compatible final linker. Import GNU assembler text and
# supported branches directly into the COFF product before serialization.
def patch(path, edits):
    text = path.read_text()
    for old, new in edits:
        if text.count(old) != 1:
            raise SystemExit(f"Unexpected Windows ARM64 assembly hook near {old}")
        text = text.replace(old, new)
    path.write_text(text)


patch(source.parent.parent / "global_asm.rs", [
    ("    assembler: PathBuf,", "    assembler: PathBuf,\n    pub(crate) windows_text: Option<bool>,"),
    ("        GlobalAsmConfig {\n", """        let mut config = GlobalAsmConfig {
            windows_text: (cfg!(target_os = "linux")
                && sess.opts.cg.linker.is_none() && !sess.panic_strategy().unwinds()
                && matches!(sess.opts.target_triple.to_string().as_str(),
                    "aarch64-pc-windows-msvc" | "aarch64-pc-windows-gnullvm")
            ).then_some(sess.opts.cg.save_temps),
"""),
    ("        }\n    }\n}\n\npub(crate) fn compile_global_asm(", """        };
        if config.windows_text.is_some() {
            config.assembler = PathBuf::from(if cfg!(target_arch = "aarch64") {
                "as"
            } else {
                "aarch64-linux-gnu-as"
            });
        }
        config
    }
}

pub(crate) fn compile_global_asm("""),
])
patch(source, [
    ("    objcopy: &std::path::Path,\n    producer_str: &str,",
     "    objcopy: &std::path::Path,\n    windows_text: Option<bool>,\n    producer_str: &str,"),
    ("            &aot_module.objcopy,",
     "            &aot_module.objcopy,\n            aot_module.global_asm_config.windows_text,"),
    (anchor, """    let global_asm_object = match (global_asm_object, windows_text) {
        (Some(path), Some(save_temps)) => {
            let result = rustle_windows_arm_text(&mut product.object, &path);
            if !save_temps {
                let _ = std::fs::remove_file(path);
            }
            result?;
            None
        }
        (path, _) => path,
    };

""" + anchor),
])
with source.open("a") as f:
    f.write("\n" + Path(__file__).with_name("winarm64-asm.rs").read_text())

global_source = source.parent.parent / "global_asm.rs"
patch(global_source, [
    ("    for piece in template {", """    let template_start = global_asm.len();
    for piece in template {"""),
    (r"    global_asm.push('\n');" + "\n    if is_x86 {", r"""    global_asm.push('\n');
    if cfg!(target_os = "linux")
        && tcx.sess.opts.cg.linker.is_none()
        && !tcx.sess.panic_strategy().unwinds()
        && matches!(tcx.sess.opts.target_triple.to_string().as_str(),
            "aarch64-pc-windows-msvc" | "aarch64-pc-windows-gnullvm")
    {
        rustle_arm64_naked(global_asm, template_start);
    }
    if is_x86 {"""),
])
with global_source.open("a") as f:
    f.write("\n" + Path(__file__).with_name("winarm64-naked.rs").read_text())
