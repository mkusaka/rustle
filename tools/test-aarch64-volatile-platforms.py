"""Execute AArch64 volatile scalar probes in Mach-O and COFF objects."""
import argparse
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_SP, UC_CPU_ARM64_MAX

from aarch64_probe import coff_parts, macho_parts

scalar = runpy.run_path(str(Path(__file__).with_name("test-aarch64-strict-scalars.py")))
fpcr = scalar["fpcr"]
TARGETS = ("aarch64-apple-darwin", "aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm")


def load(data, apple):
    # Only the local direct calls to volatile leaves need relocation.
    if apple:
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
