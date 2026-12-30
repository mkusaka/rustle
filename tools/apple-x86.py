"""Use the Darwin x86 CPU presets and preserve the Haswell Mach-O subtype."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def change(file, anchor, replacement):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected Darwin x86 staging anchor in " + file)
    path.write_text(text.replace(anchor, replacement))


# The CLIF ISA is shared with x86-64. Keep the subtype independently of
# target-cpu overrides and do not discard the macOS deployment version.
change("lib.rs", '    let normalized = if let Some(base) = raw.strip_suffix("-simulator")',
       '''    let normalized = if let Some(version) = raw.strip_prefix("x86_64h-apple-") {
        format!("x86_64-apple-{version}")
    } else if let Some(base) = raw.strip_suffix("-simulator")''')
change("driver/aot.rs", "    module.rustle_large = large;", """
    module.rustle_large = large;
    module.apple_haswell = tcx.sess.target.llvm_target.starts_with("x86_64h-apple-");""")
change("unwind_module.rs", "    gnu_retain: bool,", """    gnu_retain: bool,
    pub(crate) apple_haswell: bool,""")
change("unwind_module.rs", "gnu_retain: false,", "gnu_retain: false, apple_haswell: false,")
change("unwind_module.rs", "        let mut product = self.module.finish();", """
        let mut product = self.module.finish();
        if self.apple_haswell {
            use cranelift_object::object::macho;
            product.object.set_macho_cpu_subtype(macho::CPU_SUBTYPE_X86_64_H.into());
        }""")

# Darwin x64 alignment adapters are local relocation-free machine code.
change("unwind_module.rs", """        _relocs: &[ModuleReloc],
    ) -> ModuleResult<()> {
        unimplemented!()
    }""", """        _relocs: &[ModuleReloc],
    ) -> ModuleResult<()> {
        self.module.define_function_bytes(_func_id, _alignment, _bytes, _relocs)
    }""")
with (src / "abi/mod.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("darwin-call.rs").read_text())
