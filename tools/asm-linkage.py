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
