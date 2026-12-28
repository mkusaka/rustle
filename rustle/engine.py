"""Keep a real Rattle incremental compiler alive per output."""
from dataclasses import dataclass
import mmap
import os
import struct
from pathlib import Path
import subprocess
import tempfile
from .codegen import source
from .daemon import Image, ImageUpdate, Linked


class _Symbols:
    """Intern the repeated _spare names only in an unloaded static string table.

    The linker retains its untouched image. We preserve every symbol (including
    the spare ones), all section boundaries, all segments and the ELF headers.
    A different ELF layout or any uncertainty leaves the image untouched.
    """

    @classmethod
    def inspect(cls, data):
        read = data.region if isinstance(data, Image) else lambda start, stop: data[start:stop]
        if len(data) < 64 or read(0, 7) != b"\x7fELF\x02\x01\x01":
            return None
        kind, arch, version, _, ph, sh, _, ehsize, psz, pn, ssz, sn, names = (
            struct.unpack_from("<HHIQQQIHHHHHH", read(0, 64), 16))
        if ((kind, arch, version, ph, ehsize, psz, ssz) != (3, 62, 1, 64, 64, 56, 64)
                or not 0 < pn < 256 or not 0 < names < sn < 256
                or ph + pn*psz > sh or sh + sn*ssz != len(data)):
            return None
        start = ph + pn*psz
        header = read(0, start)
        for pos in range(ph, start, psz):
            _, _, offset, _, _, size, _, _ = struct.unpack_from("<II6Q", header, pos)
            # Even the last partial page of a load segment is off limits.
            start = max(start, (offset + size + 4095) & ~4095)
        section_data = read(sh, len(data))
        sections = list(struct.iter_unpack("<II4QIIQQ", section_data))
        tables = [sec for sec in sections if sec[1] == 2]
        if len(tables) != 1:
            return None
        sym = tables[0]
        index = sym[6]
        if not 0 < index < sn or index == names or sym[9] != 24 or sym[5] % 24:
            return None
        strings = sections[index]
        lo, mid, hi = sym[4], strings[4], strings[4]+strings[5]
        if (strings[1] != 3 or sym[2] or strings[2] or not start <= lo < mid < hi <= sh
                or lo+sym[5] != mid):
            return None
        for sec in sections:
            if sec is sym or sec is strings:
                continue
            if sec[6] == index:
                return None
            if sec[1] != 8 and sec[5]:
                end = sec[4] + sec[5]
                if end > sh or (sec[4] < hi and lo < end):
                    return None

        raw = read(lo, hi)
        table = memoryview(raw)[mid-lo:]
        if table[0] or table[-1]:
            return None
        # Rattle gives each symbol its own string slot. Never merge overlapping
        # strings, suffix references or a slot containing any unrelated bytes.
        offsets = [v[0] for v in struct.iter_unpack("<I20x", memoryview(raw)[:mid-lo])]
        offsets.append(hi-mid)
        if offsets[0] != 0:
            return None
        compact = bytearray(raw)
        first = None
        for i, (a, b) in enumerate(zip(offsets, offsets[1:])):
            if not a < b <= hi-mid or table[b-1]:
                return None
            if b-a < 7 or table[a:a+7] != b"_spare\0":
                continue
            if bytes(table[a+7:b]).strip(b"\0"):
                continue
            if first is None:
                first = a
            else:
                struct.pack_into("<I", compact, i*24, first)
                pos = mid-lo+a
                compact[pos:pos+6] = bytes(6)
        if first is None:
            return None
        result = cls()
        result.header = header
        result.sections = section_data
        result.lo, result.mid, result.hi = lo, mid, hi
        result.raw, result.compact = raw, bytes(compact)
        result.size = len(data)
        return result

    def matches(self, data):
        return (len(data) == self.size and data[:len(self.header)] == self.header
                and data[-len(self.sections):] == self.sections
                and self.raw.startswith(memoryview(data)[self.lo:self.hi]))

    def project(self, data, old=None):
        return Image.capture(data, old, self.lo, self.compact)


@dataclass(frozen=True)
class DirectImage:
    """A private base for the direct linker. Offsets refer to its original ELF."""
    image: Image
    symbols: _Symbols | None

    @classmethod
    def capture(cls, raw):
        symbols = _Symbols.inspect(raw)
        return cls(symbols.project(raw) if symbols else Image.capture(raw, None), symbols)

    def apply(self, edits):
        edits = list(edits)
        sym = self.symbols
        if not sym:
            return DirectImage(self.image.patched(edits), None)
        ordinary = []
        for offset, data in edits:
            if type(offset) is not int or not isinstance(data, bytes):
                raise ValueError("invalid native linker patch")
            end = offset + len(data)
            if (len(sym.header) <= offset and end <= len(self.image)-len(sym.sections)
                    and (end <= sym.lo or offset >= sym.hi)):
                ordinary.append((offset, data))
            elif (len(data) == 24 and sym.lo <= offset and end <= sym.mid
                  and (offset-sym.lo) % 24 == 0
                  and sym.raw.startswith(data[:4], offset-sym.lo)):
                # link::Image rewrites the symbol's size and address alongside
                # the body. Keep its interned name if st_name did not change.
                ordinary.append((offset+4, data[4:]))
            else:
                # Metadata changed. Restore the original symbol slots before
                # applying any edits, then recheck layout and aliases. Only
                # these blocks need rebuilding, even when a symbol is added.
                table = bytearray(self.image.region(sym.lo, sym.mid))
                for pos in range(0, len(table), 24):
                    table[pos:pos+4] = sym.raw[pos:pos+4]
                restore = [(sym.lo, bytes(table)), (sym.mid, sym.raw[sym.mid-sym.lo:])]
                raw = self.image.patched([*restore, *edits])
                updated = _Symbols.inspect(raw)
                if updated:
                    return DirectImage(raw.patched([(updated.lo, updated.compact)]), updated)
                return DirectImage(raw, None)
        return DirectImage(self.image.patched(ordinary), sym)


class Worker:
    def __init__(self, binary, incremental):
        self.tmp = tempfile.TemporaryDirectory(prefix="rustle-")
        self.root = Path(self.tmp.name)
        self.output = self.root / "program"
        self.src = self.root / "app.rt"
        self.log = tempfile.TemporaryFile()
        self.proc = None
        # Only Rustle-generated scalar code enters this unit. Select the native
        # library semantics so Preview 4 does not insert calls to core traps.
        # Checked operations are rejected by the MIR adapter.
        self.cmd = [binary, "build", "--unproved", "--threads", "1",
                    "--library-crates", "app", "--crate-name", "app", "--output", "program", "app=app.rt"]
        self.incremental = incremental
        self.symbols = None

    def close(self):
        if self.proc is not None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
            self.proc = None
        self.log.close()
        self.tmp.cleanup()

    def __del__(self):
        if hasattr(self, "proc"):
            self.close()

    def compile(self, text, old=None):
        self.src.write_text(text)
        self.log.seek(0)
        self.log.truncate()
        if self.incremental:
            if self.proc is None:
                self.proc = subprocess.Popen(self.cmd + ["--incremental"], cwd=self.root,
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=self.log)
            else:
                self.proc.stdin.write(b"\n")
                self.proc.stdin.flush()
            ok = self.proc.stdout.readline().strip() == b"ok"
        else:
            ok = subprocess.run(self.cmd, cwd=self.root, stderr=self.log).returncode == 0
        if not ok:
            self.log.seek(0)
            raise ValueError("Rattle build failed: " + self.log.read(4096).decode(errors="replace"))
        if not self.incremental:
            return self.output.read_bytes()
        with self.output.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            if self.symbols is None or not self.symbols.matches(data):
                self.symbols = _Symbols.inspect(data)
            return self.symbols.project(data, old) if self.symbols else Image.capture(data, old)


class Rattle:
    def __init__(self, binary, incremental):
        self.binary = binary
        self.incremental = incremental

    def __call__(self, objects, entry):
        worker = Worker(self.binary, self.incremental)
        image = worker.compile(source(objects, entry))
        if not self.incremental:
            worker.close()
            return image
        return Linked(image, (worker, image))

    def update(self, objects, entry, previous, changed, removed):
        worker, old = previous
        if worker.proc is None or worker.proc.poll() is not None:
            return None
        # Hold the old inode open to distinguish upstream patching from replacement.
        try:
            with worker.output.open("rb") as before:
                image = worker.compile(source(objects, entry), old)
                if not os.path.samestat(os.fstat(before.fileno()), worker.output.stat()):
                    return Linked(image, (worker, image))
        except (FileNotFoundError, BrokenPipeError):
            return None
        if len(image) != len(old):
            return Linked(image, (worker, image))
        return ImageUpdate(image, (worker, image))
