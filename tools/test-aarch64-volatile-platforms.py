"""Execute AArch64 volatile scalar probes in ELF, Mach-O and COFF objects."""
import argparse
from io import BytesIO
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_SP, UC_CPU_ARM64_MAX

from aarch64_probe import coff_parts, macho_parts

scalar = runpy.run_path(str(Path(__file__).with_name("test-aarch64-strict-scalars.py")))
fpcr = scalar["fpcr"]
TARGETS = ("aarch64-unknown-linux-pauthtest", "aarch64-unknown-uefi",
           "aarch64-apple-darwin", "aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm")


def load(data, apple):
    # Only the local direct calls to volatile leaves need relocation.
    if data.startswith(b"\x7fELF"):
        # Some GNU linkers reject the PAuthTest property note. Load only
        # executable sections, leaving the object and its notes intact.
        elf = ELFFile(BytesIO(data))
        if elf["e_machine"] != "EM_AARCH64" or elf.elfclass != 64 or not elf.little_endian:
            raise AssertionError("expected little-endian AArch64 ELF")
        text = {i: (s.data(), []) for i, s in enumerate(elf.iter_sections()) if s["sh_flags"] & 4}
        table = elf.get_section_by_name(".symtab")
        symbols = {i: (s.name, s["st_shndx"], s["st_value"], None)
                   for i, s in enumerate(table.iter_symbols())}
        for sec in elf.iter_sections():
            if not isinstance(sec, RelocationSection) or sec["sh_info"] not in text:
                continue
            for rel in sec.iter_relocations():
                if rel["r_addend"] or rel["r_info_type"] not in (282, 283):
                    raise AssertionError("expected AArch64 JUMP26 or CALL26 without addend")
                text[sec["sh_info"]][1].append((rel["r_offset"], rel["r_info_sym"], None))
        expected = None
    elif apple:
        sections, symbols = macho_parts(data)
        text = {i: (body, [(site, info & 0xffffff, info >> 24) for site, info in sites])
                for i, (body, sites) in sections.items()}
        # ARM64_RELOC_BRANCH26, external symbol, 4 bytes, PC-relative
        expected = 0x2d
    else:
        sections, symbols = coff_parts(data)
        text = {i: (body, sites) for i, (_, flags, body, sites) in sections.items() if flags & 0x20}
        expected = 3  # IMAGE_REL_ARM64_BRANCH26
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
    cpu.mem_map(0x10000, fpcr["SP"] - 0x10000)
    cpu.reg_write(UC_ARM64_REG_SP, fpcr["SP"])
    cpu.reg_write(UC_ARM64_REG_LR, fpcr["END"])
    base = {}
    address = 0x100000
    for index, (body, _) in text.items():
        base[index] = address
        address += (len(body) + 15) & ~15
    if address >= fpcr["END"]:
        raise AssertionError("test code too large")
    for index, (body, sites) in text.items():
        code = bytearray(body)
        for site, symbol, kind in sites:
            op, = struct.unpack_from("<I", code, site)
            if kind != expected or op not in (0x94000000, 0x14000000):
                raise AssertionError(("unexpected branch relocation", hex(op), kind))
            _, section, offset, _ = symbols[symbol]
            delta = base[section] + offset - (base[index] + site)
            if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
                raise AssertionError(("invalid branch displacement", delta))
            struct.pack_into("<I", code, site, op | ((delta >> 2) & 0x3ffffff))
        cpu.mem_write(base[index], bytes(code))
    return cpu, {name: base[sec] + off for name, sec, off, _ in symbols.values() if sec in base}


def main(compiler, plugin):
    for target in TARGETS:
        apple = "apple" in target
        for level in (0, 3):
            with tempfile.TemporaryDirectory() as cwd:
                subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", target,
                                "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                                "--emit=obj", "-o", "volatile.o", "-"],
                               cwd=cwd, input=scalar["fixture"](), check=True)
                cpu, addresses = load(Path(cwd, "volatile.o").read_bytes(), apple)
            count = sum(scalar["check"](cpu, addresses, w, 0, store, kind, False, prefix, apple)
                        for prefix, w, _ in scalar["scalars"]() for store in (False, True)
                        for kind in ("unaligned", "repeat", "discard") if not (store and kind == "discard"))
            count += sum(scalar["check"](cpu, addresses, 128, 0, store, "", False, "fat", apple)
                         for store in (False, True))
            print(f"{target} O{level}: {count} volatile scalar accesses passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)))
