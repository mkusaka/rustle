"""Load the sections needed by ARM64 Windows atomic helpers."""
from pathlib import Path
import runpy
import struct

from unicorn import UC_HOOK_CODE

coff_parts = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["coff_parts"]


class Runtime:
    def __init__(self, members, keep):
        self.objects = {}
        self.globals = {}
        self.segments = {}
        self.next = 0x100000
        for obj in members:
            data = obj.read_bytes()
            if data[:2] != b"\x64\xaa":
                continue
            sections, symbols = coff_parts(data)
            self.objects[obj] = sections, symbols
            table, = struct.unpack_from("<I", data, 8)
            for index, (name, section, offset, storage) in symbols.items():
                if storage == 2 and section > 0:
                    self.globals[name] = obj, section, offset
                if storage == 105:  # IMAGE_SYM_CLASS_WEAK_EXTERNAL
                    alias, = struct.unpack_from("<I", data, table + (index + 1) * 18)
                    _, body, at, _ = symbols[alias]
                    if body > 0:
                        self.globals.setdefault(name, (obj, body, at))
        self.entries = {name: self.address(*self.globals[name]) for name in keep}

    def address(self, obj, section, offset):
        key = obj, section
        if key in self.segments:
            return self.segments[key][0] + offset
        sections, symbols = self.objects[obj]
        name, flags, raw, sites = sections[section]
        base = self.next
        self.next += (max(1, len(raw)) + 4095) & -4096
        assert self.next < 0x800000
        # Uninitialized COFF data has no bytes at the file offset.
        code = bytearray(len(raw)) if flags & 0x80 else bytearray(raw)
        self.segments[key] = base, code
        for pos, sym, kind in sites:
            ref, index, addend, _ = symbols[sym]
            dest = self.address(obj, index, addend) if index > 0 else self.address(*self.globals[ref])
            pc = base + pos
            word, = struct.unpack_from("<I", code, pos)
            if kind == 14:  # ADDR64
                value, = struct.unpack_from("<Q", code, pos)
                struct.pack_into("<Q", code, pos, value + dest)
                continue
            if kind == 3:  # BRANCH26
                assert word in (0x14000000, 0x94000000) and (dest - pc) % 4 == 0
                word |= (dest - pc) >> 2 & 0x3ffffff
            elif kind == 4:  # PAGEBASE_REL21
                assert word & 0xffffffe0 == 0x90000000
                pages = (dest >> 12) - (pc >> 12)
                word |= (pages & 3) << 29 | (pages >> 2 & 0x7ffff) << 5
            elif kind in (6, 7):  # PAGEOFFSET_12A and PAGEOFFSET_12L
                assert word & 0x3ffc00 == 0
                scale = word >> 30 if kind == 7 else 0
                assert dest % (1 << scale) == 0
                word |= (dest & 4095) >> scale << 10
            else:
                raise AssertionError((name, ref, kind))
            struct.pack_into("<I", code, pos, word)
        return base + offset

    def load(self, cpu, symbols, executed):
        def record(cpu, address, size, mnemonic):
            executed.append(mnemonic)

        for (obj, num), (base, data) in self.segments.items():
            if data:
                cpu.mem_write(base, bytes(data))
            if self.objects[obj][0][num][1] & 0x20:  # IMAGE_SCN_CNT_CODE
                for off in range(0, len(data) - 3, 4):
                    instruction, = struct.unpack_from("<I", data, off)
                    # Ignore register operands and acquire/release bits.
                    if instruction & 0xffa07c00 == 0x48207c00:
                        mnemonic = "casp"
                    elif instruction & 0xff20fc00 == 0xf8200000:
                        mnemonic = "ldadd"
                    else:
                        continue
                    cpu.hook_add(UC_HOOK_CODE, record, mnemonic, begin=base + off, end=base + off)
        symbols.update(self.entries)
