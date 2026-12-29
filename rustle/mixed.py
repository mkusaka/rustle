"""Resident hosted Quick cache and conservative relinking for local dev binaries."""
from collections import OrderedDict
import fcntl
import hashlib
import os
import stat
import re
from pathlib import Path
import struct
import subprocess
import threading
import shutil

from .daemon import Image, _Clone, _Sparse, _publish, _receive, _reflink, _send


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
        # Keep all debug and unwind records and their RELAs in the key.
        # Quick text itself must remain free of linker writes.
        for rel in sections:
            if rel[1] not in (4, 9):
                continue
            check(rel[1] == 4 and rel[2] in (0, 64) and sections[rel[6]] == table)
            check(rel[9] == 24 and rel[5] % 24 == 0 and rel[4]+rel[5] <= len(data))
            target = sections[rel[7]]
            names = sections[unpack("H", 62)[0]]
            check(target[1] == 1 and names[1] == 3)
            check(target[4]+target[5] <= len(data) and names[4]+names[5] <= len(data))
            begin = names[4] + target[0]
            end = data.index(b"\0", begin, names[4]+names[5])
            frames = data[begin:end] == b".eh_frame"
            if frames:
                check(target[2] == 2 and target[8] == 8)
            else:
                check(target[2] == 0 and data[begin:end] in (b".debug_info", b".debug_line"))
            for pos in range(rel[4], rel[4]+rel[5], 24):
                offset, kind, symbol, addend = unpack("QIIq", pos)
                check(0 < symbol < table[5]//24)
                if not frames:
                    check(kind in (1, 10) and offset + (8 if kind == 1 else 4) <= target[5])
                    continue
                # Only a PC32 initial-location field referencing the beginning
                # of a Quick text section. A changed CFA program forces relink.
                check(kind == 2 and addend == 0 and offset >= 32 and offset % 8 == 0)
                check(offset + 9 <= target[5])
                length, cie, initial, size, aug = unpack("IIIIB", target[4]+offset-8)
                check(cie == offset-4 and initial == aug == 0)
                check(length >= 13 and offset-4+length <= target[5])
                _, info, _, sh, value, _ = unpack("IBBHQQ", table[4]+24*symbol)
                check(info == 3 and value == 0 and 0 < sh < count)
                text = sections[sh]
                check(text[1] == 1 and text[2] == 6 and text[5] == size)
                name = names[4] + text[0]
                check(data[name:name+13] == b".text.rustle.")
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
        # Only Quick objects need a mutable copy to mask the function bytes.
        data = bytearray(data)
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
    view = memoryview(raw)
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
        data = view[pos+60:pos+60+length]
        offset = pos
        pos += 60 + length + length % 2
        if name == b"/":
            check(index is None)
            index = bytes(data)
            continue
        if name == b"//":
            names = bytes(data)
            continue
        if name.startswith(b"/"):
            start = int(name[1:])
            check(0 <= start < len(names))
            name = names[start:names.index(b"/\n", start)]
        else:
            name = name.removesuffix(b"/")
        if name in (b"lib.rmeta", b"lib.rmeta-link"):
            continue
        check(name.endswith(b".rcgu.o") and data[:4] == b"\x7fELF")
        offsets[offset] = len(members)
        members.append(object_key(data, b".rustle_quick." in name, code))
    check(index and pos == len(raw))
    count, = struct.unpack_from(">I", index)
    check(count <= len(index)//4-1)
    order = tuple(offsets.get(i) for i in struct.unpack_from(f">{count}I", index, 4))
    check(None not in order)
    return members, order, index[4+4*count:]


def stamp(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns)


def optional_stamp(path):
    try:
        return stamp(path)
    except FileNotFoundError:
        return None


LIB_FLAGS = {"-lgcc_s", "-lutil", "-lrt", "-lpthread", "-lm", "-ldl", "-lc"}
SYSTEM_LIBS = {"lib" + flag[2:] for flag in LIB_FLAGS} | {"libgcc", "libc_nonshared"}


def search_inputs(directory, system=False, cache=None):
    # A dangling symlink can become a valid library without any change to
    # its containing directory. Likewise, an incompatible file may be
    # replaced in place. Neither appears in the previous dependency file.
    identity = optional_stamp(directory)
    entries = {directory: identity}
    if identity is None:
        return entries
    # Only reuse candidate names and parsed Paths. Re-stat every file
    # even on a hit, including symlinks that were previously dangling.
    key = directory, system
    saved = cache.get(key) if cache is not None else None
    if saved is not None and saved[0] == identity:
        candidates = saved[1]
        cache.move_to_end(key)
    else:
        candidates = [directory / name for name in sorted(os.listdir(directory))
                      if name.startswith("lib") and (name.endswith(".a") or ".so" in name)
                      and (not system or name.partition(".")[0] in SYSTEM_LIBS)]
        # Bound retained paths across workspaces and unusual library trees.
        if cache is not None and len(candidates) <= 256:
            cache[key] = identity, candidates
            cache.move_to_end(key)
            if len(cache) > 32:
                cache.popitem(last=False)
    for candidate in candidates:
        entries[candidate] = optional_stamp(candidate)
    return entries


def bfd_tools(msg, cache=None, search_cache=None):
    """Only accept the system GNU toolchain and its default search policy."""
    path, library, runtime, prefix, compiler, runpath, _ = msg["env"]
    check(msg.get("unsafe_env") is False and path and not any(
        v is not None for v in (library, prefix, compiler, runpath)))
    # The client linker and the daemon need not have the same cwd.
    check(all(directory.startswith("/") for directory in path.split(":")))
    tools = []
    for name in ("gcc", "ld.bfd"):
        selected = shutil.which(name, path=path)
        system = Path("/usr/bin") / name
        # Exact matches need no symlink traversal. Keep the checks for
        # aliases such as a merged /bin and re-run PATH lookup each time.
        if selected != str(system):
            check(selected and Path(selected).parent.resolve() == system.parent.resolve()
                  and Path(selected).resolve() == system.resolve())
        tools.append(system)

    # Probing the two drivers takes seven subprocesses. Recheck resolution
    # on every link, but only repeat probes if a tool or a system search
    # directory changed. The cache belongs to one daemon under link_lock.
    if cache is None:
        cache = {}
    if not cache or any(optional_stamp(p) != saved for p, saved in cache.items()):
        discovered = discover_bfd(tools)
        cache.clear()
        cache.update(discovered)
    identities = list(cache.items())
    if runtime is not None:
        for directory in runtime.split(":"):
            d = Path(directory)
            check(d.is_absolute())
            identities.extend(search_inputs(d, cache=search_cache).items())
    return identities


def discover_bfd(tools):
    # Never run an executable or load a plugin from a client's search path in
    # the daemon. A custom compiler, linker or specs file needs a normal link.
    def query(tool, arg):
        try:
            return subprocess.check_output([tool, arg], cwd="/", env={"LC_ALL": "C", "PATH": "/usr/bin"},
                                           stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           text=True, timeout=3).strip()
        except subprocess.SubprocessError as exc:
            raise ValueError("unrecognized GNU toolchain") from exc

    gcc, ld = tools
    check(query(gcc, "-print-file-name=specs") == "specs")
    check(query(gcc, "-print-prog-name=ld.bfd") == "ld.bfd")
    tools.extend([Path(query(gcc, "-print-prog-name=collect2")),
                  Path(query(gcc, "-print-file-name=liblto_plugin.so"))])
    check(all(p.is_absolute() and p.is_file() for p in tools))
    searches = dict(line.split(": ", 1) for line in query(gcc, "-print-search-dirs").splitlines())
    verbose = query(ld, "--verbose")
    check(verbose.startswith("GNU ld ") and "--dependency-file" in query(ld, "--help"))
    directories = re.findall(r'SEARCH_DIR\("=?(/[^"]+)"\)', verbose)
    check(directories and len(directories) == verbose.count("SEARCH_DIR("))
    for group in ("libraries", "programs"):
        value = searches.get(group, "")
        check(value.startswith("="))
        directories.extend(value[1:].split(":"))
    # Include absent directories, since a new file can shadow a recorded input.
    identities = {p: stamp(p) for p in tools}
    visited = set()
    for directory in sorted(set(directories)):
        d = Path(directory)
        check(d.is_absolute())
        # GCC and BFD enumerate many aliases of the same directory. Keep
        # each path's identity, but scan its candidate libraries only once.
        identity = identities[d] = optional_stamp(d)
        if identity is not None:
            canonical = os.path.realpath(d)
            if canonical not in visited:
                identities.update(search_inputs(d, system=True))
                visited.add(canonical)
    return identities


def check_archive_header(path):
    # A thin archive refers to external members that the key does not track.
    # Read only the magic, without fetching a full buffer for each sysroot rlib.
    with path.open("rb", buffering=0) as archive:
        check(archive.read(8) == b"!<arch>\n")


def bfd_dependencies(text, args, output):
    """Require the complete BFD Make rule and matching duplicate phony rules."""
    rule, phony = text.split("\n\n", 1)
    lines = rule.splitlines()
    continuation = " " + chr(92)
    check(lines[0] == f"{output}:" + continuation)
    inputs = []
    for i, line in enumerate(lines[1:], 1):
        suffix = continuation if i < len(lines)-1 else ""
        name = line.removesuffix(suffix).strip()
        check(line == "  " + name + suffix and re.fullmatch(r"/[a-zA-Z0-9._/+@-]+", name))
        inputs.append(name)
    check(phony == "\n\n".join(name + ":" for name in inputs) + "\n")
    explicit = {arg for arg in args if arg.endswith((".o", ".rlib")) and arg != str(output)}
    check(explicit and explicit.issubset(inputs))
    implicit = {Path(name) for name in inputs if name not in explicit}
    names = {path.name for path in implicit}
    check({"crti.o", "crtn.o", "libc.so", "libc.so.6", "libgcc_s.so.1"} <= names)
    for path in implicit:
        check(path.is_file())
        if path.suffix == ".a":
            check_archive_header(path)
    return {path: stamp(path) for path in implicit}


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


def manifest(msg, bfd_cache=None, search_cache=None):
    """All non-leaf input bytes, Quick layout, ordered flags and rlib identities."""
    args = iter(msg["args"])
    driver = msg.get("compiler", "cc")
    bfd = driver == "gcc"
    linker = "-fuse-ld=bfd" if bfd else "-fuse-ld=lld"
    check(driver in ("cc", "gcc") and msg["args"].count(linker) == 1)
    key = [msg["cwd"], msg["env"], driver]
    if bfd:
        key.append(bfd_tools(msg, bfd_cache, search_cache))
    else:
        compiler = shutil.which("cc", path=msg["env"][0])
        check(compiler and Path(compiler).is_absolute())
        key.append((compiler, stamp(Path(compiler))))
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
                key.append(search_inputs(path, cache=search_cache))
        elif arg.startswith("-"):
            check(arg in LIB_FLAGS or arg in {"-m64", "-Wl,--as-needed", "-Wl,-Bstatic", "-Wl,-Bdynamic",
                          linker, "-Wl,--eh-frame-hdr", "-Wl,-z,noexecstack",
                          "-Wl,--strip-debug", "-Wl,--gc-sections", "-pie", "-Wl,-z,relro,-z,now", "-nodefaultlibs"}
                  or (not bfd and arg.startswith("-B/") and arg.endswith("/gcc-ld")))
            if arg.startswith("-B/"):
                lld = Path(arg[2:]) / "ld.lld"
                key.append(stamp(lld))
                key.append(stamp(lld.parent.parent / "rust-lld"))
            key.append(arg)
        elif arg.endswith(".o"):
            # A test harness can have dozens of objects. Read each in full,
            # without constructing Paths and buffered readers for every CGU.
            name = os.path.basename(arg)
            check(os.path.isabs(arg) and name != ".o")
            with open(arg, "rb", buffering=0) as obj:
                data = obj.read()
            check(not bfd or data.startswith(b"\x7fELF"))
            key.append(object_key(data, ".rustle_quick." in name, code))
        else:
            path = Path(arg)
            check(path.is_absolute() and path.suffix == ".rlib")
            st = path.stat()
            if "rustlib" not in path.parts and st.st_size <= 16 << 20:
                # archive_key checks the magic on the same bytes it parses.
                key.append((arg, archive_key(path, code)))
                continue
            if bfd:
                check_archive_header(path)
            key.append((arg, st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns))
    check(output and code)
    return output, key, code


def linked_image(output):
    # Capture a private base on the initial link so even the first edit can
    # use CoW after Cargo removes the executable. Parse the same snapshot
    # that later patches use, independent of mutations to public hard links.
    with os.fdopen(os.open(output, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        check(stat.S_ISREG(info.st_mode) and info.st_size <= 64 << 20)
        base = None
        if hasattr(fcntl, "FICLONE"):
            try:
                candidate = _Clone(output.parent)
                if _reflink(candidate.file, src):
                    base = candidate
            except OSError:
                pass
        data = (base.file if base else src).read(info.st_size + 1)
        check(len(data) == info.st_size)
        return data, base, info.st_mode & 0o777


def _prewrite_enabled():
    return os.getenv("RUSTLE_PREWRITE") == "1" and os.getenv("RUSTLE_SYNC", "1") != "0"


def _counts():
    return dict(completed_images=0, completed_bytes=0, published_images=0,
                published_bytes=0, failed_attempts=0)


def prewrite_status(server):
    if server is None or server.prewrite is None:
        return dict(enabled=server is None and _prewrite_enabled(), busy=False, **_counts())
    slot = server.prewrite
    with slot.lock:
        # A client may receive its reply before prepare() starts the next
        # worker. Observe that interval without waiting on the link lock.
        busy = slot.busy or server.link_lock.locked()
        return dict(enabled=True, busy=busy, **slot.counts)


class _Prewrite:
    """Prepare at most one private executable for the next hosted edit."""

    def __init__(self):
        self.lock = threading.Lock()
        self.ready = None
        self.pending = None
        self.busy = False
        self.used = 0
        self.counts = _counts()

    def __del__(self):
        if self.ready:
            self.ready[1].close()

    def failed(self):
        with self.lock:
            self.counts["failed_attempts"] += 1

    def published(self):
        with self.lock:
            self.counts["published_images"] += 1
            self.counts["published_bytes"] += self.used

    def prepare(self, path, image, base):
        if isinstance(base, _Clone) or not hasattr(os, "O_TMPFILE"):
            return
        with self.lock:
            if self.busy:
                # A fallback can publish before the previous fdatasync
                # finishes. Keep only the latest immutable generation so
                # the next edit need not fall back again for stale bytes.
                self.pending = path.parent, image, base
                return
            if self.ready:
                if self.ready[0] is image:
                    return
                self.ready[1].close()
                self.ready = None
            self.busy = True
        try:
            threading.Thread(target=self._write, args=(path.parent, image, base),
                             daemon=True).start()
        except RuntimeError:
            with self.lock:
                self.counts["failed_attempts"] += 1
                self.pending = None
                self.busy = False

    def _write(self, directory, image, layout):
        try:
            while True:
                dst = None
                try:
                    fd = os.open(directory, os.O_TMPFILE | os.O_RDWR, 0o600)
                    dst = os.fdopen(fd, "r+b")
                    count = (layout or _Sparse(image)).write(dst, image)
                    dst.flush()
                    os.fdatasync(fd)
                except OSError:
                    if dst is not None:
                        dst.close()
                    dst = None
                with self.lock:
                    if dst is None:
                        self.counts["failed_attempts"] += 1
                    else:
                        self.counts["completed_images"] += 1
                        self.counts["completed_bytes"] += count
                    pending, self.pending = self.pending, None
                    if pending is None or pending[1] is image:
                        if dst is not None:
                            self.ready = image, dst, count
                        self.busy = False
                        return
                # Discard the old inode outside the lock. Do not start a
                # second worker or let status observe an idle interval.
                if dst is not None:
                    dst.close()
                directory, image, layout = pending
        except BaseException:
            with self.lock:
                self.pending = None
                self.busy = False
            raise

    def take(self, path, old):
        with self.lock:
            if self.ready is None or self.ready[0] is not old:
                return None
            _, dst, count = self.ready
            self.ready = None
        # Force linkat(AT_SYMLINK_FOLLOW) with dst_dir_fd. A plain link
        # call would try to link the procfs symlink across filesystems.
        try:
            name = ".rustle-" + os.urandom(16).hex()
            directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.link(f"/proc/self/fd/{dst.fileno()}", name, dst_dir_fd=directory,
                        follow_symlinks=True)
            finally:
                os.close(directory)
        except (OSError, NotImplementedError):
            self.failed()
            dst.close()
            return None
        self.used = count
        return dst, path.parent / name


class Mixed:
    def __init__(self, adapter):
        self.adapter = adapter
        self.lock = threading.Lock()
        self.link_lock = threading.Lock()
        self.bfd_cache = {}
        self.search_cache = OrderedDict()
        self.leaves = OrderedDict()
        self.images = OrderedDict()
        self.worker = None
        self.prewrite = _Prewrite() if _prewrite_enabled() else None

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
        # Negotiate compact code only with clients that requested it.
        if delta.get("hex") is True:
            reply = dict(code_hex=[self.leaves[h].hex() for h in hashes])
        else:
            reply = dict(code=[list(self.leaves[h]) for h in hashes])
        while len(self.leaves) > 4096:
            self.leaves.popitem(last=False)
        _send(writer, **reply)

    def link(self, msg, reader, writer):
        try:
            output, key, code = manifest(msg, self.bfd_cache, self.search_cache)
        except (OSError, ValueError, struct.error, IndexError, StopIteration):
            _send(writer, hit=False, record=False, reason="unsupported")
            return
        prior = self.images.get(output)
        if prior and prior[0] == key and unchanged(prior[4]):
            _, old, offsets, base, deps, mode = prior
            edits = [(offsets[n], body) for n, body in code.items()
                     if old.region(offsets[n], offsets[n]+len(body)) != body]
            image = old.patched(edits)
            if self.prewrite:
                self.prewrite.used = 0
            kind, written, copied, cloned, base = _publish(
                output, old, image, edits, base, True, mode=mode, prewrite=self.prewrite)
            if kind == "unchanged":
                image = old
            self.images[output] = key, image, offsets, base, deps, mode
            _send(writer, hit=True, publish=kind, patch_bytes=written, copied_bytes=copied,
                  cloned_bytes=cloned, changed=len(edits),
                  prepared_bytes=self.prewrite.used if self.prewrite else 0)
            if self.prewrite:
                self.prewrite.prepare(output, image, base)
            return
        _send(writer, hit=False, record=True)
        reply = _receive(reader)
        check(reply["op"] == "linked")
        try:
            if msg.get("compiler") == "gcc":
                deps = bfd_dependencies(reply["deps"], msg["args"], output)
            else:
                deps = dependencies(reply["deps"], msg["args"])
            data, base, mode = linked_image(output)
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
        image = Image.capture(data, None)
        self.images[output] = key, image, offsets, base, deps, mode
        while len(self.images) > 4:
            self.images.popitem(last=False)
        _send(writer, hit=False, reason="inputs" if prior else "cold")
        if self.prewrite:
            self.prewrite.prepare(output, image, base)
