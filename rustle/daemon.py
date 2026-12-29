"""Per-output incremental codegen and atomic publication for trusted local builds.

compile_fn(name, body) produces a reusable object. link_fn(objects, entry)
returns ELF bytes or Linked. A stateful linker can additionally implement
update(objects, entry, old_state, changed, removed), returning Patches, an ImageUpdate, a full Linked or None
to request a full link. Objects and prior state must be treated as immutable.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import socket
import socketserver
import stat
import struct
import tempfile
import threading
import time
from dataclasses import dataclass, field

VERSION = 1
MAX_FRAME = 64 << 20


_BLOCK = 65536


@dataclass(frozen=True)
class Image:
    """Immutable blocks shared with the last committed ELF, never the next worker write."""
    blocks: tuple[bytes, ...]
    length: int

    @classmethod
    def capture(cls, data, previous, offset=0, replacement=b""):
        if not 0 <= offset <= len(data) - len(replacement):
            raise ValueError("projection outside ELF")
        old = previous.blocks if isinstance(previous, cls) else ()
        blocks = []
        end = offset + len(replacement)
        with memoryview(data) as view, memoryview(replacement) as patch:
            for i, start in enumerate(range(0, len(data), _BLOCK)):
                stop = min(start+_BLOCK, len(data))
                if start >= end or stop <= offset:
                    block = view[start:stop]
                elif offset <= start and stop <= end:
                    block = patch[start-offset:stop-offset]
                else:
                    # Only two blocks can straddle the projected metadata.
                    block = b"".join((view[start:max(start, offset)],
                                      patch[max(start-offset, 0):stop-offset],
                                      view[min(end, stop):stop]))
                # startswith accepts a buffer and compares in C without a copy.
                if i < len(old) and len(old[i]) == len(block) and old[i].startswith(block):
                    blocks.append(old[i])
                else:
                    blocks.append(bytes(block))
                del block
        return cls(tuple(blocks), len(data))

    def __len__(self):
        return self.length

    def region(self, start, stop):
        """Read a contiguous range for ELF metadata parsing only."""
        if not 0 <= start <= stop <= len(self):
            raise ValueError("invalid image range")
        parts = []
        while start < stop:
            index, within = divmod(start, _BLOCK)
            parts.append(memoryview(self.blocks[index])[within:within+stop-start])
            start += _BLOCK-within
        return b"".join(parts)

    def patched(self, edits):
        """Apply ordered link::Patches, including overlapping and cross-block writes."""
        changed = {}
        for offset, data in edits:
            if (type(offset) is not int or not isinstance(data, bytes)
                    or not 0 <= offset <= self.length-len(data)):
                raise ValueError("invalid native linker patch")
            written = 0
            while written < len(data):
                i, within = divmod(offset+written, _BLOCK)
                amount = min(_BLOCK-within, len(data)-written)
                if i not in changed:
                    changed[i] = bytearray(self.blocks[i])
                changed[i][within:within+amount] = data[written:written+amount]
                written += amount
        blocks = list(self.blocks)
        for i, block in changed.items():
            if block != blocks[i]:
                blocks[i] = bytes(block)
        return Image(tuple(blocks), self.length)


def _slice(image, start, stop):
    # Only aligned blocks or pages are requested by diff and sparse detection.
    if isinstance(image, Image):
        block, index = divmod(start, _BLOCK)
        if index + stop - start > _BLOCK:
            raise ValueError("unaligned image block")
        return image.blocks[block][index:index+stop-start]
    return image[start:stop]


@dataclass(frozen=True)
class Linked:
    image: bytes | Image
    state: object = None


@dataclass(frozen=True)
class Patches:
    edits: list[tuple[int, bytes]]
    state: object


@dataclass(frozen=True)
class ImageUpdate:
    """An incremental linker that has already materialized its new image."""
    image: bytes | Image
    state: object


def _diff(old, new):
    """Compare entire chunks in C, scanning only changed pages byte by byte."""
    if len(old) != len(new):
        raise ValueError("incremental image resized")
    edits = []
    for chunk in range(0, len(old), _BLOCK):
        if _slice(old, chunk, chunk+_BLOCK) == _slice(new, chunk, chunk+_BLOCK):
            continue
        for start in range(chunk, min(chunk+_BLOCK, len(old)), 4096):
            a, b = _slice(old, start, start+4096), _slice(new, start, start+4096)
            if a == b:
                continue
            i = 0
            while i < len(a):
                # Most of each dirty page also matches. Skip identical runs
                # without walking each remaining byte in Python.
                if a[i:i+256] == b[i:i+256]:
                    i += 256
                    continue
                if a[i] == b[i]:
                    i += 1
                    continue
                j = i + 1
                while j < len(a) and a[j] != b[j]:
                    j += 1
                edits.append((start+i, b[i:j]))
                i = j
    return edits


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _manifest(functions):
    return {name: _digest(body) for name, body in functions.items()}


def _apply(image, edits):
    result = bytearray(image)
    end = 0
    for offset, data in sorted(edits, key=lambda edit: edit[0]):
        if not isinstance(data, bytes) or not end <= offset <= len(image) - len(data):
            raise ValueError("invalid or overlapping linker patch")
        result[offset : offset + len(data)] = data
        end = offset + len(data)
    return bytes(result)


class _Clone:
    """A private anonymous snapshot, independent of any public hard links."""

    def __init__(self, directory):
        self.file = tempfile.TemporaryFile(dir=directory)

    def __del__(self):
        if hasattr(self, "file"):
            self.file.close()


def _reflink(destination, source):
    try:
        fcntl.ioctl(destination.fileno(), fcntl.FICLONE, source.fileno())
        return True
    except OSError:
        # CoW is optional. A failed clone must not leave any stale bytes.
        destination.seek(0)
        destination.truncate(0)
        return False


_IOV_MAX = max(1, os.sysconf("SC_IOV_MAX"))
_PAGE = 4096
_ZERO = bytes(_PAGE)


class _Sparse:
    """Omit zero pages on filesystems without reflinks. Keep trap padding intact."""

    def __init__(self, image):
        self.holes = {i for i in range(0, len(image), _PAGE) if _slice(image, i, i+_PAGE) == _ZERO}

    def after(self, image, edits):
        # Only pages touched by this patch can become allocated or free.
        updated = _Sparse(b"")
        updated.holes = self.holes.copy()
        pages = {i for offset, data in edits
                 for i in range(offset - offset % _PAGE, offset + len(data), _PAGE)}
        for i in pages:
            if _slice(image, i, i+_PAGE) == _ZERO:
                updated.holes.add(i)
            else:
                updated.holes.discard(i)
        return updated

    def write(self, dst, image):
        def write_range(start, end):
            if not isinstance(image, Image):
                dst.seek(start)
                dst.write(memoryview(image)[start:end])
                return
            # Write contiguous runs directly from immutable blocks. Clip the
            # end first: both boundaries may be inside the same block.
            while start < end:
                first, offset = divmod(start, _BLOCK)
                last = min((end - 1) // _BLOCK, first + _IOV_MAX - 1)
                parts = list(image.blocks[first:last + 1])
                parts[-1] = memoryview(parts[-1])[:end - last * _BLOCK]
                if offset:
                    parts[0] = memoryview(parts[0])[offset:]
                written = os.pwritev(dst.fileno(), parts, start)
                if not written:
                    raise OSError(errno.EIO, "short ELF write")
                start += written

        start = 0
        for hole in sorted(self.holes):
            if start < hole:
                write_range(start, hole)
            start = hole + _PAGE
        if start < len(image):
            write_range(start, len(image))
        else:
            dst.truncate(len(image))
        return len(image) - len(self.holes) * _PAGE


def _matches_output(src, image):
    """Check the entire published image with bounded, reusable scratch space."""
    if len(image) <= _BLOCK:
        return src.read(len(image) + 1) == _slice(image, 0, len(image))
    with memoryview(bytearray(min(len(image), 4 * _BLOCK))) as buf:
        for start in range(0, len(image), len(buf)):
            size = min(len(buf), len(image) - start)
            if src.readinto(buf[:size]) != size:
                return False
            # startswith compares the buffer directly in C. Comparing two
            # memoryviews with == would visit elements individually.
            if isinstance(image, Image):
                for offset in range(0, size, _BLOCK):
                    block = image.blocks[(start + offset) // _BLOCK]
                    part = buf[offset:min(size, offset + _BLOCK)]
                    if len(block) != len(part) or not block.startswith(part):
                        return False
            elif not image.startswith(buf[:size], start):
                return False
    return not src.read(1)


def _publish(output, old, image, edits, base, retain, *, mode=0o755, prewrite=None):
    """Never patch a published inode. A failed write leaves the old file in place."""
    if not isinstance(image, (bytes, Image)) or len(image) < 4 or _slice(image, 0, 4) != b"\x7fELF":
        raise ValueError("linker did not produce an ELF image")
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info and not stat.S_ISREG(info.st_mode):
        raise ValueError("refusing to replace a non-regular output")
    valid = False
    if old is not None and info and info.st_size == len(old) and info.st_mode & stat.S_IXUSR:
        # Check content, not only mtimes. Hard links are safe because we replace
        # the directory entry and never write through the old file descriptor.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
            valid = _matches_output(src, old)
    if valid and old == image:
        return "unchanged", 0, 0, 0, base
    patch = old is not None and (valid or info is None) and edits is not None
    ready = prewrite.take(path, old) if patch and prewrite else None
    if ready:
        staged, name = ready
    else:
        staged = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".rustle-", delete=False)
        name = staged.name
    try:
        with staged:
            # A missing output is normal when Cargo unlinks it. The base
            # always comes from our private snapshot, never the public inode.
            cloned = patch and isinstance(base, _Clone) and _reflink(staged, base.file)
            sparse = None
            replay = cloned or bool(ready)
            if ready:
                sparse = (base or _Sparse(old)).after(image, edits)
                copied = 0
            elif not patch:
                sparse = _Sparse(image)
                sparse.write(staged, image)
            elif not cloned:
                layout = base if isinstance(base, _Sparse) else _Sparse(old)
                sparse = layout.after(image, edits)
                # The private image already includes every edit. Write it
                # once when the sparse layout is stable. For hole changes
                # keep the old layout and replay edits so a single byte
                # in a hole does not force a whole page copy.
                replay = layout.holes != sparse.holes
                copied = layout.write(staged, old if replay else image)
            if replay:
                for offset, data in edits:
                    staged.seek(offset)
                    staged.write(data)
            if patch:
                result = ("patch", sum(len(data) for _, data in edits),
                          0 if cloned else copied, len(old) if cloned else 0)
            else:
                result = ("full", 0, 0, 0)
            staged.flush()
            snapshot = None
            if retain and hasattr(fcntl, "FICLONE") and not isinstance(base, _Sparse):
                try:
                    snapshot = _Clone(path.parent)
                    if not _reflink(snapshot.file, staged):
                        snapshot = None
                except OSError:
                    snapshot = None
            if retain and snapshot is None:
                snapshot = sparse if sparse is not None else _Sparse(image)
            os.fchmod(staged.fileno(), mode)
            # Only the explicit dev option omits the file durability barrier.
            # Closing and atomically replacing the staged file remain mandatory.
            if os.getenv("RUSTLE_SYNC", "1") != "0":
                os.fsync(staged.fileno())
        os.replace(name, path)
    except BaseException:
        if ready:
            prewrite.failed()
        Path(name).unlink(missing_ok=True)
        raise
    if ready:
        prewrite.published()
    return (*result, snapshot)


@dataclass
class _Snapshot:
    session: str
    entry: str
    generation: int
    hashes: dict
    bodies: dict
    deps: dict
    objects: dict
    linked: Linked
    base: _Clone | _Sparse | None


@dataclass
class _Target:
    lock: threading.Lock = field(default_factory=threading.Lock)
    previous: _Snapshot | None = None


def _invalidated(previous, deps, changed, removed):
    # Only record dependencies baked into the generated object, e.g. inlining
    # or layout. A normal call relocation is resolved by the linker.
    reverse = {}
    for edges in (previous.deps, deps):
        for caller, callees in edges.items():
            for callee in callees:
                reverse.setdefault(callee, set()).add(caller)
    dirty = changed | removed
    dirty.update(k for k in deps if deps[k] != previous.deps.get(k))
    todo = list(dirty)
    while todo:
        for caller in reverse.get(todo.pop(), ()):
            if caller not in dirty:
                dirty.add(caller)
                todo.append(caller)
    return dirty - removed


class Cache:
    def __init__(self, compile_fn, link_fn):
        self.compile_fn = compile_fn
        self.link_fn = link_fn
        self.targets = {}
        self.lock = threading.Lock()

    def build(self, session, functions, output, dependencies=None, entry="entry"):
        return self._build(session, _manifest(functions), output, dependencies, entry,
                           lambda names: {k: functions[k] for k in names})

    def _build(self, session, hashes, output, dependencies, entry, request):
        if not session or not isinstance(session, str) or not isinstance(hashes, dict):
            raise ValueError("session and function manifest required")
        if entry not in hashes:
            raise ValueError("missing entry function")
        dependencies = dependencies or {}
        if dependencies.keys() - hashes.keys():
            raise ValueError("unknown dependency owner")
        deps = {k: frozenset(dependencies.get(k, ())) for k in hashes}
        if any(not targets <= hashes.keys() for targets in deps.values()):
            raise ValueError("unresolved dependency")
        path = Path(output)
        if not path.name or path.name in {".", ".."}:
            raise ValueError("invalid output filename")
        path = path.parent.resolve() / path.name
        with self.lock:
            target = self.targets.setdefault(path, _Target())
        # Hold this output's lock across the short manifest/body exchange. A
        # disconnected client abandons the transaction without consuming a generation.
        with target.lock:
            previous = target.previous
            gen = previous.generation + 1 if previous else 1
            if previous and (session, entry) != (previous.session, previous.entry):
                previous = None
            needed = {k for k in hashes if not previous or previous.hashes.get(k) != hashes[k]}
            delta = request(sorted(needed))
            if delta.keys() != needed or _manifest(delta) != {k: hashes[k] for k in needed}:
                raise ValueError("body delta does not match manifest")
            bodies = {k: delta[k] if k in delta else previous.bodies[k] for k in hashes}
            removed = set(previous.hashes) - hashes.keys() if previous else set()
            dirty = _invalidated(previous, deps, needed, removed) if previous else needed
            start = time.perf_counter_ns()
            objects = {
                k: self.compile_fn(k, bodies[k]) if k in dirty else previous.objects[k]
                for k in sorted(hashes)
            }
            compiled_at = time.perf_counter_ns()
            edits = None
            reason = None
            if previous and not dirty and not removed:
                linked, mode = previous.linked, "cached"
            else:
                update = getattr(self.link_fn, "update", None)
                patch = None
                if previous and update and previous.linked.state is not None:
                    patch = update(objects, entry, previous.linked.state, dirty, removed)
                if isinstance(patch, Linked):
                    linked, mode, reason = patch, "full", "Rattle replaced or resized the image"
                elif isinstance(patch, ImageUpdate):
                    # The Rattle worker already returned the complete result.
                    # Avoid duplicating it twice to reconstruct the same bytes.
                    edits = _diff(previous.linked.image, patch.image)
                    linked = Linked(patch.image, patch.state)
                    mode = "incremental"
                elif patch is not None:
                    edits = patch.edits
                    linked = Linked(_apply(previous.linked.image, edits), patch.state)
                    mode = "incremental"
                else:
                    mode = "full"
                    reason = "cold" if not previous else "linker requires full image"
                    result = self.link_fn(objects, entry)
                    linked = result if isinstance(result, Linked) else Linked(result)
            linked_at = time.perf_counter_ns()
            old = previous.linked.image if previous else None
            publish, patch_bytes, copied_bytes, cloned_bytes, base = _publish(
                path, old, linked.image, edits, previous.base if previous else None,
                linked.state is not None,
            )
            target.previous = _Snapshot(session, entry, gen, hashes, bodies, deps, objects, linked, base)
            metrics = getattr(linked.state, "metrics", {}) if mode != "cached" else {}
            return dict(generation=gen, compiled=len(dirty), reused=len(objects)-len(dirty),
                        sent=len(delta), body_bytes=sum(len(v.encode()) for v in delta.values()),
                        removed=len(removed), link=mode, reason=reason,
                        publish=publish, patch_bytes=patch_bytes, copied_bytes=copied_bytes,
                        cloned_bytes=cloned_bytes,
                        synced=publish != "unchanged" and os.getenv("RUSTLE_SYNC", "1") != "0",
                        snapshot_bytes=(sum(len(block) for i, block in enumerate(linked.image.blocks)
                                            if not isinstance(old, Image) or i >= len(old.blocks)
                                            or block is not old.blocks[i])
                                        if isinstance(linked.image, Image) else 0),
                        sparse_bytes=(len(old)-copied_bytes-cloned_bytes if publish == "patch" else 0),
                        compile_ns=compiled_at-start, link_ns=linked_at-compiled_at,
                        publish_ns=time.perf_counter_ns()-linked_at,
                        **{k: metrics[k] for k in ("kept_patch", "mir_changes") if k in metrics})


def _send(stream, **fields):
    packet = json.dumps(dict(v=VERSION, **fields), separators=(",", ":")).encode()
    if len(packet) > MAX_FRAME:
        raise ValueError("message too large")
    stream.write(struct.pack("!I", len(packet)) + packet)
    stream.flush()


def _receive(stream):
    header = stream.read(4)
    if len(header) != 4:
        raise ConnectionError("client or daemon disconnected")
    size, = struct.unpack("!I", header)
    if not 0 < size <= MAX_FRAME:
        raise ValueError("invalid frame length")
    msg = json.loads(stream.read(size))
    if not isinstance(msg, dict) or msg.get("v") != VERSION:
        raise ValueError("unsupported protocol")
    if "error" in msg:
        raise RuntimeError(msg["error"])
    return msg


def _process(cache, reader, writer, identity=None):
    """Handle one transaction. Return the operation or None on disconnect."""
    try:
        msg = _receive(reader)
        op = msg["op"]
        if op == "stop":
            _send(writer, stopping=True)
            return "stop"
        if op == "status":
            from .mixed import prewrite_status
            with cache.lock:
                count = len(cache.targets)
                server = getattr(cache, "mixed", None)
            _send(writer, targets=count, pid=os.getpid(), identity=identity,
                  prewrite=prewrite_status(server))
        elif op in ("mixed", "leaves"):
            if not identity or msg.get("identity") != identity:
                raise RuntimeError("stale direct daemon")
            from .mixed import Mixed
            with cache.lock:
                if not hasattr(cache, "mixed"):
                    cache.mixed = Mixed(cache.link_fn.adapter)
                server = cache.mixed
            with (server.link_lock if op == "mixed" else server.lock):
                if op == "mixed":
                    server.link(msg, reader, writer)
                else:
                    server.bodies(msg, reader, writer)
        elif op == "begin":
            if msg.get("identity") != identity:
                raise RuntimeError("stale daemon, run cargo rustle daemon stop")

            def request(names):
                _send(writer, need=names)
                response = _receive(reader)
                if response["op"] != "finish":
                    raise ValueError("build aborted")
                return response["bodies"]

            result = cache._build(
                msg["session"], msg["hashes"], msg["output"], msg["deps"], msg["entry"], request
            )
            _send(writer, result=result)
        else:
            raise ValueError("unknown request")
    except (ConnectionError, TimeoutError):
        return None
    except Exception as exc:
        _send(writer, error=str(exc))
    return "continue"


def serve_stream(reader, writer, compile_fn, link_fn):
    """Serve a dedicated client over a pair of binary streams until EOF/stop."""
    cache = Cache(compile_fn, link_fn)
    while _process(cache, reader, writer) == "continue":
        pass


class _Handler(socketserver.StreamRequestHandler):
    timeout = 30
    wbufsize = 65536

    def handle(self):
        try:
            if _process(self.server.cache, self.rfile, self.wfile, self.server.identity) == "stop":
                self.server.shutdown()
        except OSError:
            pass


class _Server(socketserver.ThreadingUnixStreamServer):
    request_queue_size = 32


def _private_dir(path):
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("socket directory must be private and owned by the current user")


class _Pipe:
    """Length-delimited IO with deadlines so abandoned clients cannot block a target."""

    def __init__(self, stack, path, flags, timeout=30):
        self.fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
        stack.callback(os.close, self.fd)
        info = os.fstat(self.fd)
        if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError("invalid FIFO")
        self.timeout = timeout

    def read(self, n):
        data = bytearray()
        while len(data) < n:
            if not select.select([self.fd], [], [], self.timeout)[0]:
                raise TimeoutError("timed out reading FIFO")
            part = os.read(self.fd, n - len(data))
            if not part:
                raise ConnectionError("FIFO disconnected")
            data.extend(part)
        return data

    def write(self, data):
        pending = memoryview(data)
        while pending:
            if not select.select([], [self.fd], [], self.timeout)[1]:
                raise TimeoutError("timed out writing FIFO")
            pending = pending[os.write(self.fd, pending):]

    def flush(self):
        pass


def _serve_fifo(path, cache, identity):
    # A single atomic write to the rendezvous pipe advertises a fresh pair
    # of private, per-connection pipes. No two clients share response data.
    stop = threading.Event()

    def handle(ticket):
        try:
            with ExitStack() as stack:
                _private_dir(ticket / "in")
                writer = _Pipe(stack, ticket / "out", os.O_WRONLY)
                reader = _Pipe(stack, ticket / "in", os.O_RDONLY)
                if _process(cache, reader, writer, identity) == "stop":
                    stop.set()
        except OSError:
            pass  # The client exited before completing the transaction.

    os.mkfifo(path, 0o600)
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=16) as pool:
        listener = _Pipe(stack, path, os.O_RDWR)
        pending = b""
        while not stop.is_set():
            if not select.select([listener.fd], [], [], 0.1)[0]:
                continue
            pending += os.read(listener.fd, 4096)
            lines = pending.split(b"\n")
            pending = lines.pop()
            for line in lines:
                if re.fullmatch(rb"rustle-[a-zA-Z0-9_]{1,32}", line):
                    pool.submit(handle, path.parent / line.decode())
            if len(pending) > 40:
                pending = b""


def serve(socket_path, compile_fn, link_fn, identity=None, *, transport="auto"):
    """Use AF_UNIX by default, or named pipes on hosts that prohibit sockets."""
    path = Path(socket_path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private_dir(path)
    if transport not in ("auto", "unix", "fifo"):
        raise ValueError("invalid transport")
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            mode = path.lstat().st_mode
            if not (stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode)):
                raise ValueError("refusing to remove an unrelated file")
            path.unlink()
        except FileNotFoundError:
            pass
        cache = Cache(compile_fn, link_fn)
        try:
            if transport != "fifo":
                try:
                    server = _Server(str(path), _Handler)
                except PermissionError:
                    if transport == "unix":
                        raise
                else:
                    with server:
                        server.cache = cache
                        server.identity = identity
                        server.serve_forever(poll_interval=0.1)
                    return
            _serve_fifo(path, cache, identity)
        finally:
            path.unlink(missing_ok=True)


@contextmanager
def _channel(socket_path):
    path = Path(socket_path)
    _private_dir(path)
    if not stat.S_ISFIFO(path.lstat().st_mode):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(300)
            conn.connect(str(path))
            with conn.makefile("rwb") as stream:
                yield stream, stream
        return
    with tempfile.TemporaryDirectory(dir=path.parent, prefix="rustle-") as tmp, ExitStack() as stack:
        ticket = Path(tmp)
        for name in ("in", "out"):
            os.mkfifo(ticket / name, 0o600)
        reader = _Pipe(stack, ticket / "out", os.O_RDONLY, 300)
        # Establish the request writer before the server opens its reader.
        writer = _Pipe(stack, ticket / "in", os.O_RDWR, 300)
        try:
            listener = _Pipe(stack, path, os.O_WRONLY)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                raise ConnectionRefusedError("daemon is not running") from exc
            raise
        listener.write(ticket.name.encode() + b"\n")
        yield reader, writer


def build_stream(reader, writer, session, functions, output, *, dependencies=None, entry="entry",
                 identity=None):
    """Send a complete manifest followed by only the bodies requested by the server."""
    _send(writer, op="begin", session=session, identity=identity, hashes=_manifest(functions),
          output=os.path.abspath(output), deps=dependencies or {}, entry=entry)
    names = _receive(reader)["need"]
    _send(writer, op="finish", bodies={k: functions[k] for k in names})
    return _receive(reader)["result"]


def build(socket_path, session, functions, output, *, dependencies=None, entry="entry", identity=None):
    with _channel(socket_path) as (reader, writer):
        return build_stream(reader, writer, session, functions, output,
                            dependencies=dependencies, entry=entry, identity=identity)


def control(socket_path, op):
    if op not in {"status", "stop"}:
        raise ValueError("expected status or stop")
    with _channel(socket_path) as (reader, writer):
        _send(writer, op=op)
        return _receive(reader)
