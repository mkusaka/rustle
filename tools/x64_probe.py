"""Read executable bytes and the small relocation subset used by x64 ABI fixtures."""
from io import BytesIO
import re
from struct import unpack_from

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection


def string(data, at):
    return data[at:data.index(b"\0", at)].decode()


def elf(data):
    image = ELFFile(BytesIO(data))
    if image["e_machine"] != "EM_X86_64" or image.elfclass != 64 or not image.little_endian:
        raise AssertionError("expected AMD64 ELF")
    sections = {}
    for i, section in enumerate(image.iter_sections()):
        if section["sh_flags"] & 4:
            sections[i] = section.data(), [], []
    for section in image.iter_sections():
        if isinstance(section, RelocationSection) and section["sh_info"] in sections:
            symtab = image.get_section(section["sh_link"])
            for r in section.iter_relocations():
                kind = {4: "call", 9: "got"}.get(r["r_info_type"]) if r["r_addend"] == -4 else None
                name = symtab.get_symbol(r["r_info_sym"]).name
                sections[section["sh_info"]][2].append((r["r_offset"], kind, name))
    for sym in image.get_section_by_name(".symtab").iter_symbols():
        i = sym["st_shndx"]
        if i in sections and sym.name:
            sections[i][1].append((sym["st_value"], sym.name))
    yield from sections.values()


def coff(data):
    machine, count, _, table, entries, optional, _ = unpack_from("<HHIIIHH", data)
    if machine not in (0x8664, 0xaa64) or optional:
        raise AssertionError("expected x64 or ARM64 COFF")
    strings = table + entries * 18
    names = {}
    symbols = {}
    i = 0
    while i < entries:
        raw, value, section, _, storage, aux = unpack_from("<8sIhHBB", data, table + i*18)
        name = (string(data, strings + unpack_from("<I", raw, 4)[0]) if raw[:4] == bytes(4)
                else raw.rstrip(b"\0").decode())
        names[i] = name
        if storage in (2, 3):
            symbols.setdefault(section, []).append((value, name))
        i += 1 + aux
    for i in range(count):
        at = 20 + i*40
        size, offset, rel, _, num, _, flags = unpack_from("<IIIIHHI", data, at + 16)
        if not flags & 0x20:
            continue
        name = data[at:at+8].rstrip(b"\0").decode()
        if name.startswith("/"):
            name = string(data, strings + int(name[1:]))
        sites = []
        for j in range(num):
            pos, index, kind = unpack_from("<IIH", data, rel + j*10)
            sites.append((pos, "rel32" if machine == 0x8664 and kind == 4 else None, names[index]))
        yield name, data[offset:offset+size], symbols.get(i+1, []), sites


def macho(data):
    magic, cpu, _, obj, count = unpack_from("<5I", data)
    if (magic, cpu, obj) != (0xfeedfacf, 0x1000007, 1):
        raise AssertionError("expected x64 Mach-O")
    at = 32
    index = 0
    sections = {}
    for _ in range(count):
        cmd, size = unpack_from("<II", data, at)
        if cmd == 0x19:
            for j in range(unpack_from("<I", data, at+64)[0]):
                pos = at + 72 + 80*j
                index += 1
                if data[pos:pos+16].rstrip(b"\0") == b"__text":
                    sections[index] = unpack_from("<QQIIII", data, pos+32)
        elif cmd == 2:
            table, entries, strings = unpack_from("<III", data, at+8)
        at += size
    names = []
    symbols = {}
    for i in range(entries):
        raw, flags, section, _, value = unpack_from("<IBBHQ", data, table + i*16)
        name = string(data, strings+raw).removeprefix("_")
        names.append(name)
        if section in sections and flags & 0x0e == 0x0e:
            symbols.setdefault(section, []).append((value - sections[section][0], name))
    for i, (_, size, offset, _, rel, num) in sections.items():
        sites = []
        for j in range(num):
            pos, spec = unpack_from("<II", data, rel + j*8)
            # External, PC-relative, four-byte BRANCH or GOT displacement.
            kind = {0x2d: "call", 0x4d: "got"}.get(spec >> 24)
            sites.append((pos, kind, names[spec & 0xffffff] if kind else ""))
        yield data[offset:offset+size], symbols.get(i, []), sites


def bodies(data):
    if data.startswith(b"\x7fELF"):
        sections = elf(data)
    elif data.startswith(b"\x64\x86"):
        sections = (entry[1:] for entry in coff(data))
    else:
        sections = macho(data)
    for raw, symbols, sites in sections:
        labels = sorted((pos, name) for pos, name in symbols if re.fullmatch(
            r"(?:read|send)_\w+(?:@@\d+)?|\.Lfn[0-9a-f]+|__rustle_winvec_[0-9a-f]+", name))
        for i, (start, name) in enumerate(labels):
            end = labels[i+1][0] if i+1 < len(labels) else len(raw)
            if not 0 <= start < end <= len(raw):
                raise AssertionError(f"invalid symbol range for {name}")
            yield name, bytearray(raw[start:end]), [(pos-start, kind, dest) for pos, kind, dest in sites
                                                    if start <= pos < end]
