"""Keep CFI but omit unused Rust exception machinery from plain SysV frames."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/debuginfo/unwind.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift unwind source near {old[:64]!r}")
    text = text.replace(old, new)


# Ohm's constructor predates the personality parameter. Bind its fixed
# symbol locally so both plain and lazy CIEs can share the same helper.
legacy = "pub(crate) fn new(module: &mut dyn Module, pic_eh_frame: bool) -> Self {"
if legacy in text:
    replace('"rust_eh_personality",', 'eh_personality,')
    replace('"DW.ref.rust_eh_personality"', '&format!("DW.ref.{eh_personality}")')
    replace(legacy, legacy + '\n        let eh_personality = "rust_eh_personality";')

replace("    cie_id: Option<CieId>,", """    cie_id: Option<CieId>,
    eh_cie_id: Option<CieId>,
    eh_personality: String,
    pic_eh_frame: bool,""")
replace(
    "        let cie_id = if let Some(mut cie) = module.isa().create_systemv_cie() {",
    """        let cie_id = Self::make_cie(module, &mut frame_table, eh_personality, pic_eh_frame, false);
        UnwindContext {
            endian,
            frame_table,
            cie_id,
            eh_cie_id: None,
            eh_personality: eh_personality.to_owned(),
            pic_eh_frame,
        }
    }

    fn make_cie(
        module: &mut dyn Module,
        frame_table: &mut FrameTable,
        eh_personality: &str,
        pic_eh_frame: bool,
        with_personality: bool,
    ) -> Option<CieId> {
        if let Some(mut cie) = module.isa().create_systemv_cie() {""",
)
replace(
    """        };

        UnwindContext { endian, frame_table, cie_id }""",
    """        }""",
)
fixme = next(line.strip() for line in text.splitlines()
             if "// FIXME only add personality function and lsda" in line)
replace(f"            {fixme}\n            " + 'if cfg!(feature = "unwinding") {',
        "            if with_personality {")
replace(
    f"                {fixme}\n                " + 'if cfg!(feature = "unwinding") {',
    """                // A function without a landing pad only needs CFI for the
                // unwinder to cross its frame. In particular, a standalone C
                // object should not pull in rust_eh_personality for empty LSDAs.
                let mut cie = self.cie_id.unwrap();
                if cfg!(feature = "unwinding")
                    && context.compiled_code().unwrap().buffer.call_sites()
                        .any(|site| !site.exception_handlers.is_empty())
                {
                    if self.eh_cie_id.is_none() {
                        self.eh_cie_id = Self::make_cie(
                            module, &mut self.frame_table, &self.eh_personality,
                            self.pic_eh_frame, true,
                        );
                    }
                    cie = self.eh_cie_id.unwrap();""",
)
replace("self.frame_table.add_fde(self.cie_id.unwrap(), fde);",
        "self.frame_table.add_fde(cie, fde);")
# RV64 and s390x PIC personality pointers use a signed 32-bit PC-relative offset to
# DW.ref.<personality>. The reference itself contains a full-width address.
replace(
    "if module.isa().triple().architecture == target_lexicon::Architecture::X86_64 {",
    """if matches!(module.isa().triple().architecture,
                        target_lexicon::Architecture::X86_64
                        | target_lexicon::Architecture::S390x
                        | target_lexicon::Architecture::Riscv64(_))
                    {""",
)
# The RV64 and s390x ABIs extend the signed C int parameters.
# The personality definition may be in the very CGU that needs its CIE.
i32 = "AbiParam::new(types::I32)"
if text.count(i32) != 3:
    raise SystemExit("Unexpected exception personality signature")
text = text.replace(i32, "personality_i32")
anchor = "                let personality = module"
replace(anchor, """                let mut personality_i32 = AbiParam::new(types::I32);
                if matches!(module.isa().triple().architecture, target_lexicon::Architecture::Riscv64(_) | target_lexicon::Architecture::S390x) {
                    personality_i32 = personality_i32.sext();
                }
""" + anchor)
# The nonnegative C enum _Unwind_Reason_Code is zero-extended on
# s390x, unlike the signed version and action arguments.
replace("returns: vec![personality_i32]", """returns: vec![
                                if module.isa().triple().architecture == target_lexicon::Architecture::S390x {
                                    AbiParam::new(types::I32).uext()
                                } else {
                                    personality_i32
                                },
                            ]""")
source.write_text(text)
