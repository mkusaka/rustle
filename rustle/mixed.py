"""Resident hosted Quick cache and conservative relinking for local dev binaries."""
from collections import OrderedDict
import hashlib
from pathlib import Path
import struct
import subprocess
import threading
import shutil

from .daemon import Image, _publish, _receive, _send


def check(condition):
    if not condition:
        raise ValueError("unsupported hosted link")


def symbols(data, relocatable):
    """Read defined x86-64 function symbols from the static ELF symbol table."""
    def unpack(fmt, off):
        return struct.unpack_from("<" + fmt, data, off)

    check(data[:7] == b"\x7fELF\x02\x01\x01" and unpack("H", 18)[0] == 62)
    check(unpack("H", 16)[0] in ((1,) if relocatable else (2, 3)))
    start, = unpack("Q", 40)
    stride, count = unpack("HH", 58)
    check(stride == 64 and start + count * stride <= len(data))
    sections = [unpack("IIQQQQIIQQ", start + stride*i) for i in range(count)]
    table, = [s for s in sections if s[1] == 2]
    if relocatable:
        check(not any(s[1] in (4, 9) for s in sections))
    strings = sections[table[6]]
    check(table[9] == 24 and strings[1] == 3)
    for pos in range(table[4], table[4]+table[5], 24):
        idx, info, _, sh, value, size = unpack("IBBHQQ", pos)
        if info & 15 != 2 or not sh or not size:
            continue
        section = sections[sh]
        begin = strings[4] + idx
        end = data.index(b"\0", begin, strings[4]+strings[5])
        offset = value - section[3]
        check(section[1] == 1 and section[2] & 6 == 6 and 0 <= offset <= section[5]-size)
        check(section[4]+offset+size <= len(data))
        yield bytes(data[begin:end]), section[4]+offset, size


def object_key(data, quick, code):
    if quick:
        for name, offset, size in symbols(data, True):
            check(name.startswith(b"_R") and name not in code)
            code[name] = bytes(data[offset:offset+size])
            data[offset:offset+size] = bytes(size)
    return quick, hashlib.sha256(data).digest()


def archive_key(path, code):
    """Handle GNU Rust archives. Rust metadata isn't a native linker input.
    Preserve the archive symbol index, member order and native contents.
    """
    raw = path.read_bytes()
    check(raw.startswith(b"!<arch>\n"))
    pos = 8
    members = []
    names = b""
    offsets = {}
    index = None
    while pos < len(raw):
        header = raw[pos:pos+60]
        check(header[58:] == b"`\n")
        name = header[:16].rstrip()
        length = int(header[48:58])
        check(0 <= length <= len(raw)-pos-60)
        data = raw[pos+60:pos+60+length]
        offset = pos
        pos += 60 + length + length % 2
        if name == b"/":
            check(index is None)
            index = data
            continue
        if name == b"//":
            names = data
            continue
        if name.startswith(b"/"):
            start = int(name[1:])
            check(0 <= start < len(names))
            name = names[start:names.index(b"/\n", start)]
        else:
            name = name.removesuffix(b"/")
        if name in (b"lib.rmeta", b"lib.rmeta-link"):
            continue
        check(name.endswith(b".rcgu.o") and data.startswith(b"\x7fELF"))
        offsets[offset] = len(members)
        members.append(object_key(bytearray(data), b".rustle_quick." in name, code))
    check(index and pos == len(raw))
    count, = struct.unpack_from(">I", index)
    check(count <= len(index)//4-1)
    order = tuple(offsets.get(i) for i in struct.unpack_from(f">{count}I", index, 4))
    check(None not in order)
    return members, order, index[4+4*count:]


def stamp(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns)


def dependencies(text, args):
    # lld emits a Make rule followed by one empty rule per input.
    # Unknown escaping and dependency formats disable reuse.
    paths = set()
    explicit = set(args)
    for line in text.splitlines()[1:]:
        line = line.removesuffix(chr(92)).strip()
        if not line:
            break
        if line in explicit:
            continue
        path = Path(line)
        check(path.is_absolute())
        paths.add(path)
    check(paths)
    return {path: stamp(path) for path in paths}


def unchanged(deps):
    try:
        return all(stamp(path) == previous for path, previous in deps.items())
    except OSError:
        return False


def manifest(msg):
    """All non-leaf input bytes, Quick layout, ordered flags and rlib identities."""
    args = iter(msg["args"])
    key = [msg["cwd"], msg["env"]]
    compiler = shutil.which("cc", path=msg["env"][0])
    check(compiler and Path(compiler).is_absolute())
    key.append((compiler, stamp(Path(compiler))))
    check("-fuse-ld=lld" in msg["args"])
    output = None
    code = {}
    for arg in args:
        if arg == "-o":
            check(output is None)
            output = Path(next(args))
            check(output.is_absolute())
        elif arg == "-L":
            path = Path(next(args))
            check(path.is_absolute())
            if path.name == "raw-dylibs":
                check(not any(path.iterdir()))
            else:
                check(path.name == "lib" and "rustlib" in path.parts)
                key.append((arg, str(path)))
        elif arg.startswith("-"):
            check(arg in {"-m64", "-Wl,--as-needed", "-Wl,-Bstatic", "-Wl,-Bdynamic",
                          "-lgcc_s", "-lutil", "-lrt", "-lpthread", "-lm", "-ldl", "-lc",
                          "-fuse-ld=lld", "-Wl,--eh-frame-hdr", "-Wl,-z,noexecstack",
                          "-Wl,--strip-debug", "-Wl,--gc-sections", "-pie", "-Wl,-z,relro,-z,now", "-nodefaultlibs"}
                  or (arg.startswith("-B/") and arg.endswith("/gcc-ld")))
            if arg.startswith("-B/"):
                lld = Path(arg[2:]) / "ld.lld"
                key.append(stamp(lld))
                key.append(stamp(lld.parent.parent / "rust-lld"))
            key.append(arg)
        else:
            path = Path(arg)
            check(path.is_absolute())
            if path.suffix == ".rlib":
                st = path.stat()
                if "rustlib" not in path.parts and st.st_size <= 16 << 20:
                    key.append((arg, archive_key(path, code)))
                    continue
                key.append((arg, st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns))
                continue
            check(path.suffix == ".o")
            key.append(object_key(bytearray(path.read_bytes()), ".rustle_quick." in path.name, code))
    check(output and code)
    return output, key, code


class Mixed:
    def __init__(self, adapter):
        self.adapter = adapter
        self.lock = threading.Lock()
        self.link_lock = threading.Lock()
        self.leaves = OrderedDict()
        self.images = OrderedDict()
        self.worker = None

    def compile(self, packet):
        if self.worker is None or self.worker.poll() is not None:
            self.worker = subprocess.Popen([self.adapter, "--leaves-server"], stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p = self.worker
        timer = threading.Timer(30, p.kill)
        timer.daemon = True
        timer.start()
        try:
            p.stdin.write(struct.pack("<I", len(packet)) + packet)
            p.stdin.flush()
            length, = struct.unpack("<I", p.stdout.read(4))
            check(0 < length <= 64 << 20)
            result = p.stdout.read(length)
            check(len(result) == length)
            return result
        except Exception:
            p.kill()
            p.wait()
            self.worker = None
            raise
        finally:
            timer.cancel()

    def bodies(self, msg, reader, writer):
        hashes = msg["hashes"]
        missing = {}
        for i, h in enumerate(hashes):
            if h not in self.leaves:
                missing.setdefault(h, i)
        _send(writer, need=list(missing.values()))
        delta = _receive(reader)
        check(delta["op"] == "finish")
        if missing:
            packet = bytearray(struct.pack("<4sI", b"RSL2", len(missing)))
            for h, body in zip(missing, delta["bodies"], strict=True):
                raw = struct.pack(f"<{len(body)}I", *body)
                check(hashlib.sha256(raw).hexdigest() == h)
                packet.extend(raw)
            result = self.compile(packet)
            pos = 0
            entries = {}
            for h in missing:
                size, = struct.unpack_from("<I", result, pos)
                pos += 4
                entries[h] = result[pos:pos+size]
                pos += size
            check(pos == len(result))
            self.leaves.update(entries)
        check(sum(len(self.leaves[h]) for h in hashes) <= 4 << 20)
        code = [list(self.leaves[h]) for h in hashes]
        while len(self.leaves) > 4096:
            self.leaves.popitem(last=False)
        _send(writer, code=code)

    def link(self, msg, reader, writer):
        try:
            output, key, code = manifest(msg)
        except (OSError, ValueError, struct.error, IndexError, StopIteration):
            _send(writer, hit=False, record=False, reason="unsupported")
            return
        prior = self.images.get(output)
        if prior and prior[0] == key and unchanged(prior[4]):
            _, old, offsets, base, deps, mode = prior
            edits = [(offsets[n], body) for n, body in code.items()
                     if old.region(offsets[n], offsets[n]+len(body)) != body]
            image = old.patched(edits)
            kind, written, copied, cloned, base = _publish(output, old, image, edits, base, True, mode=mode)
            self.images[output] = key, image, offsets, base, deps, mode
            _send(writer, hit=True, publish=kind, patch_bytes=written, copied_bytes=copied,
                  cloned_bytes=cloned, changed=len(edits))
            return
        _send(writer, hit=False, record=True)
        reply = _receive(reader)
        check(reply["op"] == "linked")
        try:
            deps = dependencies(reply["deps"], msg["args"])
            mode = output.stat().st_mode & 0o777
            check(output.stat().st_size <= 64 << 20)
            data = output.read_bytes()
            offsets = {}
            for name, off, size in symbols(data, False):
                if name in code:
                    check(name not in offsets and data[off:off+size] == code[name])
                    offsets[name] = off
            check(offsets.keys() == code.keys())
            ranges = sorted((pos, pos+len(code[n])) for n, pos in offsets.items())
            check(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])))
        except (OSError, ValueError, struct.error, IndexError):
            _send(writer, hit=False, reason="layout")
            return
        self.images[output] = key, Image.capture(data, None), offsets, None, deps, mode
        while len(self.images) > 4:
            self.images.popitem(last=False)
        _send(writer, hit=False, reason="inputs" if prior else "cold")
