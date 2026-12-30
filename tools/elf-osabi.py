"""Set the ELF OS ABI at object finalization, preserving ISA-specific flags."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/unwind_module.rs"
source = path.read_text()


def replace(old, new):
    global source
    if source.count(old) != 1:
        raise SystemExit("Unexpected Cranelift ELF OS ABI anchor: " + old)
    source = source.replace(old, new)


replace("        let mut product = self.module.finish();", """        use target_lexicon::OperatingSystem;
        let os = self.module.isa().triple().operating_system;
        let mut product = self.module.finish();""")
replace("""        // GNU ld ignores SHF_GNU_RETAIN on ELFOSABI_NONE objects. Only
        // advertise the GNU extension when a section actually needs it.
        if self.gnu_retain && product.object.format() == cranelift_object::object::BinaryFormat::Elf {""",
        """        // Keep the target's ABI even for retained sections. GNU ld needs
        // ELFOSABI_GNU for SHF_GNU_RETAIN on otherwise generic ELF objects.
        let target_abi = match os {
            OperatingSystem::Freebsd => elf::ELFOSABI_FREEBSD,
            OperatingSystem::Openbsd => elf::ELFOSABI_OPENBSD,
            OperatingSystem::Solaris | OperatingSystem::Illumos => elf::ELFOSABI_SOLARIS,
            OperatingSystem::Hermit => elf::ELFOSABI_STANDALONE,
            _ if self.gnu_retain => elf::ELFOSABI_GNU,
            _ => elf::ELFOSABI_NONE,
        };
        if target_abi != elf::ELFOSABI_NONE
            && product.object.format() == cranelift_object::object::BinaryFormat::Elf
        {""")
replace("os_abi: elf::ELFOSABI_GNU,", "os_abi: target_abi,")
replace("*os_abi = elf::ELFOSABI_GNU;", "*os_abi = target_abi;")
path.write_text(source)
