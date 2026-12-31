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

# Local x64 alignment adapters contain only position-independent machine code.
change("unwind_module.rs", """        _relocs: &[ModuleReloc],
    ) -> ModuleResult<()> {
        unimplemented!()
    }""", """        _relocs: &[ModuleReloc],
    ) -> ModuleResult<()> {
        self.module.define_function_bytes(_func_id, _alignment, _bytes, _relocs)?;
        let triple = self.module.isa().triple();
        if triple.binary_format == target_lexicon::BinaryFormat::Coff
            && triple.architecture == target_lexicon::Architecture::X86_64
            && self.module.declarations().get_function_decl(_func_id).name.is_none()
            && (_bytes.starts_with(&[0x48, 0x81, 0xec])
                || matches!(_bytes, [0xb8, _, _, _, _, 0xe8, 0, 0, 0, 0, 0x48, 0x81, 0xec, ..]))
        {
            // Only the private result adapter allocates a frame among
            // anonymous COFF byte functions. Require its exact epilogue.
            let pos = if _bytes[0] == 0xb8 { 10 } else { 0 };
            let frame = u32::from_le_bytes(_bytes[pos+3..pos+7].try_into().unwrap());
            assert_eq!(frame >= 4096, pos == 10);
            if pos != 0 {
                assert_eq!(_bytes[1..5], frame.to_le_bytes());
            }
            let tail = &_bytes[_bytes.len()-11..];
            assert_eq!(&tail[..6], &[0xc5, 0xf8, 0x77, 0x48, 0x81, 0xc4]);
            assert_eq!(tail[6..10], frame.to_le_bytes());
            assert_eq!(tail[10], 0xc3);
            self.unwind_context.add_win64_entry(_func_id, _bytes.len() as u32, frame);
        }
        if self.module.isa().triple().binary_format == target_lexicon::BinaryFormat::Elf {
            let rv64 = matches!(self.module.isa().triple().architecture, target_lexicon::Architecture::Riscv64(_));
            self.unwind_context.add_local_call(_func_id, _bytes, rv64);
        }
        Ok(())
    }""")
with (src / "abi/mod.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("darwin-call.rs").read_text())

with (src / "debuginfo/unwind.rs").open("a") as out:
    out.write("""
impl UnwindContext {
    // The local adapter has one of two forms. A tail jump never changes
    // the CFA. The returning form saves RBP immediately after loading
    // the target and restores it in LEAVE, just before RET.
    pub(crate) fn add_local_call(&mut self, id: FuncId, code: &[u8], rv64: bool) {
        use gimli::{Register, write::{CallFrameInstruction as Cfi, FrameDescriptionEntry}};
        let Some(cie) = self.cie_id else { return };
        let size = u32::try_from(code.len()).unwrap();
        let mut fde = FrameDescriptionEntry::new(address_for_func(id), size);
        // Only the variadic adapter allocates an 80-byte frame and
        // saves ra. RV64 volatile leaves never change sp or ra.
        let adapter = code.starts_with(&[0x13, 0x01, 0x01, 0xfb, 0x23, 0x34, 0x11, 0x00]);
        if rv64 && adapter {
            fde.add_instruction(4, Cfi::CfaOffset(80));
            fde.add_instruction(8, Cfi::Offset(Register(1), -72));
            fde.add_instruction(size - 8, Cfi::Restore(Register(1)));
            fde.add_instruction(size - 4, Cfi::CfaOffset(0));
        } else if !rv64 && code.ends_with(&[0xc9, 0xc3]) {
            let start = if code.starts_with(&[0x4c, 0x8b, 0x9c, 0x24]) { 8 } else { 3 };
            assert!(code[start..].starts_with(&[0x55, 0x48, 0x89, 0xe5]));
            let push_end = start as u32 + 1;
            fde.add_instruction(push_end, Cfi::CfaOffset(16));
            fde.add_instruction(push_end, Cfi::Offset(Register(6), -16));
            fde.add_instruction(push_end + 3, Cfi::CfaRegister(Register(6)));
            fde.add_instruction(size - 1, Cfi::Cfa(Register(7), 8));
            fde.add_instruction(size - 1, Cfi::Restore(Register(6)));
        }
        self.frame_table.add_fde(cie, fde);
    }
}
""")
