"""Use the AVX-512 mask move instructions for x86-64 asm register transfers."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/inline_asm.rs"
text = source.read_text()


def replace(old, new, count=1):
    global text
    if text.count(old) != count:
        raise SystemExit(f"Unexpected Cranelift mask transfer near {old[:64]!r}")
    text = text.replace(old, new)


for method in ("save_register", "restore_register"):
    replace(f"Self::{method}(&mut generated_asm,", f"self.{method}(&mut generated_asm,", 2)
    replace(f"    fn {method}(\n", f"    fn {method}(\n        &self,\n")

anchor = "    fn save_register(\n"
replace(anchor, '''    fn x86_scalar_mov(&self, reg: InlineAsmReg) -> &'static str {
        if reg.reg_class() != InlineAsmRegClass::X86(X86InlineAsmRegClass::kreg) {
            return "mov";
        }
        // rustc permits u8/u16 mask arguments with AVX512F. A 32- or
        // 64-bit operand requires AVX512BW. The wrapper allocates the
        // maximum register-class width (8 bytes) even for narrow values.
        if self.tcx.asm_target_features(self.enclosing_def_id).contains(&sym::avx512bw) {
            "kmovq"
        } else {
            "kmovw"
        }
    }

''' + anchor)
replace(
    'write!(generated_asm, "    mov [rbx+0x{:x}], ", offset.bytes()).unwrap();',
    'write!(generated_asm, "    {} [rbx+0x{:x}], ", self.x86_scalar_mov(reg), offset.bytes()).unwrap();',
)
replace(
    'generated_asm.push_str("    mov ");',
    'write!(generated_asm, "    {} ", self.x86_scalar_mov(reg)).unwrap();',
)
source.write_text(text)
