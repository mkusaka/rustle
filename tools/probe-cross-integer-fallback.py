"""Test wide integer arithmetic on GNU/Linux and inspect each wrapper's ELF relocations."""
import argparse
import os
from pathlib import Path
import platform
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection

TRIPLES = {"aarch64": "aarch64-unknown-linux-gnu", "riscv64": "riscv64gc-unknown-linux-gnu"}
WRAPPERS = {
    "signed_mac": "carrying_mul_add",
    "unsigned_mac": "carrying_mul_add",
    "signed_min": "integer_min",
    "unsigned_max": "integer_max",
}


def check_object(path, force):
    # Fallback definitions can be present even in direct mode. Check only
    # the relocations in each wrapper, including its section index since
    # several functions may start at address zero in a relocatable file.
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        symbols = elf.get_section_by_name(".symtab")
        relocs = [s for s in elf.iter_sections() if isinstance(s, RelocationSection)]
        for name, intrinsic in WRAPPERS.items():
            symbol, = symbols.get_symbol_by_name(name)
            if symbol["st_info"]["type"] != "STT_FUNC" or not symbol["st_size"]:
                raise AssertionError(f"missing body for {name}")
            calls = []
            for section in relocs:
                if section["sh_info"] != symbol["st_shndx"]:
                    continue
                linked = elf.get_section(section["sh_link"])
                for r in section.iter_relocations():
                    if 0 <= r["r_offset"] - symbol["st_value"] < symbol["st_size"]:
                        calls.append(linked.get_symbol(r["r_info_sym"]).name)
            if any(intrinsic in c for c in calls) != force:
                raise AssertionError(f"{name} fallback={force}: unexpected references {calls}")


def check(compiler, plugin, arch):
    target = TRIPLES[arch]
    source = Path(__file__).resolve().with_name("test-integer-intrinsics.rs")
    runner, gcc = [], "gcc"
    if platform.machine() != arch:
        gcc = arch + "-linux-gnu-gcc"
        shared = os.getenv("QEMU_LD_PREFIX", "/usr/" + arch + "-linux-gnu")
        runner = ["qemu-" + arch, "-L", os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", shared)]
    with tempfile.TemporaryDirectory() as work:
        for level, force in ((0, False), (3, False), (0, True)):
            fallback = "yes" if force else "no"
            subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--edition=2024", f"--target={target}",
                            f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd", f"-Copt-level={level}",
                            "-Ccodegen-units=1", f"-Zforce-intrinsic-fallback={fallback}",
                            "--emit=obj=probe.o,link=probe", source], cwd=work, check=True, timeout=600,
                           env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
            if level == 0:
                check_object(Path(work, "probe.o"), force)
            subprocess.run([*runner, "./probe"], cwd=work, check=True, timeout=180)
            print(f"{target} O{level} fallback={fallback} passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=TRIPLES)
    args = parser.parse_args()
    check(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.arch)
