"""Extract relocation-free read/send probes from compiler-generated ARM64 objects."""
from io import BytesIO
from struct import unpack_from

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection


def elf(data):
    image = ELFFile(BytesIO(data))
    if image["e_machine"] != "EM_AARCH64" or image.elfclass != 64 or not image.little_endian:
        raise AssertionError("unsupported AArch64 ELF format")
    relocations = {}
    sections = {}
    for index, section in enumerate(image.iter_sections()):
        if isinstance(section, RelocationSection):
            relocations.setdefault(section["sh_info"], []).extend(r["r_offset"] for r in section.iter_relocations())
        elif section["sh_flags"] & 4:
            sections[index] = section.data()
    for symbol in image.get_section_by_name(".symtab").iter_symbols():
        index = symbol["st_shndx"]
        if index in sections and symbol["st_info"]["type"] == "STT_FUNC":
            yield symbol.name, sections[index], symbol["st_value"], symbol["st_size"], relocations.get(index, ())


def coff_parts(data):
    machine, count, _, table, entries, optional, _ = unpack_from("<HHIIIHH", data)
    if machine != 0xaa64 or optional:
        raise AssertionError("unsupported ARM64 COFF format")
    sections = {}
    for n in range(count):
        at = 20 + 40 * n
        name = data[at:at+8].rstrip(b"\0").decode()
        size, offset, reloc, _, num, _, flags = unpack_from("<IIIIHHI", data, at + 16)
        sites = [unpack_from("<IIH", data, reloc + 10 * i) for i in range(num)]
        sections[n+1] = name, flags, data[offset:offset+size], sites
    strings = table + entries*18
    symbols = {}
    i = 0
    while i < entries:
        raw, value, index, _, storage, aux = unpack_from("<8sIhHBB", data, table + i*18)
        if raw[:4] == bytes(4):
            start = strings + unpack_from("<I", raw, 4)[0]
            raw = data[start:data.index(b"\0", start)]
        symbols[i] = raw.rstrip(b"\0").decode(), index, value, storage
        i += 1 + aux
    return sections, symbols


def coff(data):
    sections, symbols = coff_parts(data)
    text = {i: (body, [site for site, _, _ in sites], [])
            for i, (_, flags, body, sites) in sections.items() if flags & 0x20}
    for name, index, value, storage in symbols.values():
        if index in text and storage == 2:  # IMAGE_SYM_CLASS_EXTERNAL
            text[index][2].append((value, name))
    yield from ranges(text)


def macho_parts(data):
    magic, cpu, _, kind, count = unpack_from("<5I", data)
    if (magic, cpu, kind) != (0xfeedfacf, 0x0100000c, 1):
        raise AssertionError("unsupported ARM64 Mach-O format")
    pos = 32
    sections = {}
    index = 0
    table = None
    for _ in range(count):
        cmd, size = unpack_from("<II", data, pos)
        if cmd == 0x19:  # LC_SEGMENT_64
            for i in range(unpack_from("<I", data, pos + 64)[0]):
                at = pos + 72 + 80*i
                index += 1
                if data[at:at+16].rstrip(b"\0") != b"__text":
                    continue
                address, length, offset, _, reloc, num = unpack_from("<QQIIII", data, at + 32)
                if address:
                    raise AssertionError("expected __text at the start of the object")
                sites = [unpack_from("<II", data, reloc + 8*i) for i in range(num)]
                sections[index] = data[offset:offset+length], sites
        elif cmd == 2:  # LC_SYMTAB
            table, entries, strings = unpack_from("<III", data, pos + 8)
        pos += size
    if table is None:
        raise AssertionError("missing Mach-O symbol table")
    symbols = {}
    for i in range(entries):
        name, flags, index, _, value = unpack_from("<IBBHQ", data, table + 16*i)
        if index in sections and flags & 0x0e == 0x0e:  # N_SECT
            start = strings + name
            symbol = data[start:data.index(b"\0", start)].decode().removeprefix("_")
            symbols[i] = symbol, index, value, flags
    return sections, symbols


def macho(data):
    sections, symbols = macho_parts(data)
    text = {i: (body, [site for site, _ in sites], [])
            for i, (body, sites) in sections.items()}
    for symbol, index, value, flags in symbols.values():
        if flags & 1:  # N_EXT
            text[index][2].append((value, symbol))
    yield from ranges(text)


def ranges(sections):
    # Mach-O and COFF symbols have no size. Aliases at one address share
    # the range up to the next external definition in that section.
    for data, sites, symbols in sections.values():
        offsets = sorted({offset for offset, _ in symbols})
        ends = dict(zip(offsets, offsets[1:] + [len(data)]))
        for start, name in symbols:
            yield name, data, start, ends[start] - start, sites


def probe_code(data, limit, prefixes=("read_", "send_")):
    reader = elf if data.startswith(b"\x7fELF") else coff if data[:2] == b"\x64\xaa" else macho
    code = {}
    for name, section, start, size, sites in reader(data):
        if not name.startswith(prefixes):
            continue
        if name in code or start % 4 or size % 4 or not 0 < size < limit or start + size > len(section):
            raise AssertionError(f"invalid executable range for {name}")
        if any(start <= site < start + size for site in sites):
            raise AssertionError(f"unresolved relocation in {name}")
        code[name] = section[start:start+size]
    if not code:
        raise AssertionError("missing ARM64 probes")
    return code
