"""Include separate GNU as output in standalone Linux x86-64 object files."""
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
        "    global_asm_config: GlobalAsmConfig,\n    merge_asm: bool,")
replace(
    "        global_asm_config,",
    """        global_asm_config,
        merge_asm: tcx.sess.target.os == rustc_target::spec::Os::Linux
            && tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
            && tcx.sess.opts.output_types.contains_key(&OutputType::Object),""",
)
replace(
    """        compile_cgu(
            prof,
            dcx.handle(),""",
    """        let merge_asm = module.module_llvm.merge_asm;
        let mut compiled = compile_cgu(
            prof,
            dcx.handle(),""",
)
replace(
    """        .unwrap_or_else(|err| dcx.handle().fatal(err))
    }

    fn serialize_module""",
    """        .unwrap_or_else(|err| dcx.handle().fatal(err));
        // rustc copies only the main object for --emit=obj. Fold assembly
        // into it before caching and don't link the second object again
        // when the caller also asks for --emit=link.
        if merge_asm && let Some(asm) = compiled.global_asm_object.take() {
            let object = compiled.object.as_ref().unwrap();
            rustle_merge_asm(object, &asm, cgcx.save_temps)
                .unwrap_or_else(|err| dcx.handle().fatal(format!("merging assembly: {err}")));
        }
        compiled
    }

    fn serialize_module""",
)
text += r'''
fn rustle_merge_asm(
    object: &std::path::Path,
    asm: &std::path::Path,
    save_temps: bool,
) -> std::io::Result<()> {
    use std::{fs, io, path, process::Command};
    let object = path::absolute(object)?;
    let asm = path::absolute(asm)?;
    let merged = object.with_extension("merged.o");
    let status = Command::new("ld.bfd")
        .arg("-r")
        .arg("-o")
        .arg(&merged)
        .arg(&object)
        .arg(&asm)
        .status()?;
    if !status.success() {
        let _ = fs::remove_file(&merged);
        return Err(io::Error::other(format!("ld.bfd -r exited with {status}")));
    }
    fs::rename(merged, object)?;
    if !save_temps {
        fs::remove_file(asm)?;
    }
    Ok(())
}
'''
source.write_text(text)
