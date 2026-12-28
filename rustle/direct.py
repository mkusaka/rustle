"""Map checked Rustle graphs to the native MIR adapter, without a Rattle frontend."""
import json
import struct
import subprocess

from .codegen import TERMS, index, validate_calls
from .verified import Verified


# RSU1 uses little-endian u32 words. Entry is function zero. Each function
# stores local and argument counts, local types, block count, then instruction
# streams delimited by terminators. Local numbers put parameters first, as
# required by Rattle. Opcodes must match tools/mir-adapter.rt.
OPS = ("const", "copy", "not", "add", "sub", "and", "or", "xor", "eq", "ne",
       "lt", "le", "gt", "ge", "return", "jump", "branch", "call", "abort", "box",
       "alloc", "store", "load", "free")


def encode(data):
    validate_calls(data)
    entry = data["entry"]
    functions = data["functions"]
    ids = {name: i for i, name in enumerate([entry, *sorted(functions.keys() - {entry})])}
    return _packet([_body(functions[k], ids) for k in ids])


def _packet(fragments):
    if sum(map(len, fragments)) + 8 > 64 << 20:
        raise ValueError("direct MIR input too large")
    return b"".join([struct.pack("<4sI", b"RSU1", index(len(fragments), 65536)), *fragments])


def _body(fn, ids):
    raw = bytearray()

    def put(*words):
        raw.extend(struct.pack(f"<{len(words)}I", *words))
        if len(raw) > 64 << 20:
            raise ValueError("direct MIR input too large")

    types, blocks = fn["locals"], fn["blocks"]
    argc = index(fn["args"], len(types))
    if not blocks:
        raise ValueError("missing blocks")
    put(index(len(types), 65536), argc)
    order = [*types[1:argc + 1], types[0], *types[argc + 1:]]
    put(*[("u8", "bool").index(t) for t in order])
    put(index(len(blocks), 65536))

    def local(i, expected=None):
        index(i, len(types))
        if expected and types[i] != expected:
            raise ValueError("invalid MIR operand type")
        return argc if i == 0 else i - 1 if i <= argc else i

    def target(i):
        return index(i, len(blocks))

    for block in blocks:
        if not block:
            raise ValueError("empty basic block")
        capacity = initialized = 0
        for j, (op, *args) in enumerate(block):
            if (op in TERMS or op == "abort") != (j == len(block) - 1):
                raise ValueError("invalid terminator")
            if capacity and (op in TERMS or op in ("abort", "box", "alloc")):
                raise ValueError("buffer must be released within one block")
            put(OPS.index(op))
            if op == "abort":
                if args:
                    raise ValueError("abort takes no arguments")
            elif op == "return":
                src, = args
                put(local(src, types[0]))
            elif op == "jump":
                dest, = args
                put(target(dest))
            elif op == "branch":
                test, yes, no = args
                put(local(test, "bool"), target(yes), target(no))
            elif op == "call":
                dst, callee, argv, dest = args
                put(local(dst), ids[callee], index(len(argv), 65536),
                    *map(local, argv), target(dest))
            elif op == "const":
                dst, val = args
                put(local(dst), index(val, 2 if types[dst] == "bool" else 256))
            elif op == "box":
                dst, src = args
                put(local(dst, "u8"), local(src, "u8"))
            elif op == "alloc":
                n, = args
                capacity = index(n, 4097)
                if not capacity:
                    raise ValueError("empty allocation")
                initialized = 0
                put(capacity)
            elif op in ("store", "load"):
                slot, offset = args
                index(offset, capacity)
                if offset > initialized or (op == "load" and offset == initialized):
                    raise ValueError("uninitialized heap byte")
                if offset == initialized:
                    initialized += 1
                put(local(slot, "u8"), offset)
            elif op == "free":
                if args or not capacity:
                    raise ValueError("invalid release")
                capacity = 0
            elif op in ("copy", "not"):
                dst, src = args
                put(local(dst), local(src, types[dst]))
            else:
                dst, lhs, rhs = args
                ty = types[index(lhs, len(types))]
                if op in ("add", "sub") and ty != "u8":
                    raise ValueError("expected byte arithmetic")
                result = "bool" if op in ("lt", "le", "gt", "ge", "eq", "ne") else ty
                put(local(dst, result), local(lhs), local(rhs, ty))
    return bytes(raw)


class _Fragments:
    """Keep wire fragments stable until names, signatures or bodies change."""

    def __init__(self):
        self.ids = {}
        self.raw = {}
        self.parsed = {}
        self.fragments = {}

    def encode(self, objects, entry):
        stable = self.ids.get(entry) == 0 and self.ids.keys() == objects.keys()
        ids = self.ids if stable else {
            name: i for i, name in enumerate([entry, *sorted(objects.keys() - {entry})])}
        parsed = {}
        changed = set()
        for name, raw in objects.items():
            if self.raw.get(name) == raw:
                parsed[name] = self.parsed[name]
            else:
                changed.add(name)
                parsed[name] = fn = json.loads(raw)
                if stable:
                    prev = self.parsed[name]
                    argc = index(fn["args"], len(fn["locals"]))
                    stable = (argc == prev["args"] and
                              fn["locals"][:1 + argc] == prev["locals"][:1 + argc])
        # Every previously checked call remains valid while the signatures
        # match. An insertion or removal can renumber all direct call targets.
        if stable:
            for name in changed:
                fn = parsed[name]
                types = fn["locals"]
                for block in fn["blocks"]:
                    if block and block[-1][0] == "call":
                        _, dst, target, args, _ = block[-1]
                        callee = parsed.get(target)
                        if callee is None:
                            raise ValueError("unknown target")
                        actual = [types[index(i, len(types))] for i in [dst, *args]]
                        if actual != callee["locals"][:1 + callee["args"]]:
                            raise ValueError("incompatible call")
        else:
            validate_calls(dict(version=1, entry=entry, functions=parsed))
            changed = ids.keys()
        fragments = {k: _body(parsed[k], ids) if k in changed else self.fragments[k] for k in ids}
        payload = _packet(list(fragments.values()))
        self.ids, self.raw, self.parsed, self.fragments = ids, objects.copy(), parsed, fragments
        return payload


class Direct:
    def __init__(self, binary, adapter):
        self.compiler = Verified(binary, baseline=True) if binary else None
        self.adapter = adapter

    def invoke(self, data, *args):
        payload = encode(data)
        proc = subprocess.run([self.adapter, *args], input=payload, capture_output=True)
        if proc.returncode or not proc.stdout:
            raise ValueError("direct MIR adapter failed: " + proc.stderr[:4096].decode(errors="replace"))
        return proc.stdout

    def mir(self, data):
        return self.invoke(data)

    def __call__(self, objects, entry):
        data = dict(version=1, entry=entry,
                    functions={k: json.loads(v) for k, v in objects.items()})
        if self.compiler is None:
            return self.invoke(data, "--compile")
        return self.compiler.compile(self.mir(data))


class _State:
    def __init__(self, worker, snapshot, changed, kept_patch):
        self.worker = worker
        self.sequence = worker.sequence
        self.snapshot = snapshot
        self.metrics = dict(mir_changes=changed, kept_patch=kept_patch)


class _Worker:
    """Frame a complete RSU1 graph and receive a whole ELF or linker patches."""
    LIMIT = 64 << 20

    def __init__(self, adapter):
        self.sequence = 0
        self.fragments = _Fragments()
        self.proc = subprocess.Popen([adapter, "--incremental"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def close(self):
        if not self.proc.stdin.closed:
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()

    def __del__(self):
        if hasattr(self, "proc"):
            self.close()

    def read(self, size):
        if size > self.LIMIT:
            raise ValueError("adapter response too large")
        data = self.proc.stdout.read(size)
        if len(data) != size:
            raise ConnectionError("direct adapter disconnected")
        return data

    def build(self, objects, entry, previous=None):
        from .daemon import ImageUpdate, Linked
        from .engine import DirectImage

        payload = self.fragments.encode(objects, entry)
        # A failed publication leaves an earlier immutable snapshot in the
        # cache. Never apply a worker's next patch to that stale base.
        self.sequence += 1
        self.proc.stdin.write(struct.pack("<I", len(payload)))
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        changed, kept, kind, size = struct.unpack("<IIII", self.read(16))
        if kept > 1:
            raise ValueError("invalid adapter reuse flag")
        if kind == 0:
            snapshot = DirectImage.capture(self.read(size))
            return Linked(snapshot.image, _State(self, snapshot, changed, bool(kept)))
        if kind != 1 or previous is None or size > self.LIMIT // 12:
            raise ValueError("invalid patch response")
        edits = []
        remaining = self.LIMIT
        for _ in range(size):
            offset, count = struct.unpack("<QI", self.read(12))
            remaining -= 12 + count
            if remaining < 0:
                raise ValueError("adapter patches too large")
            edits.append((offset, self.read(count)))
        snapshot = previous.snapshot.apply(edits)
        return ImageUpdate(snapshot.image, _State(self, snapshot, changed, bool(kept)))


class DirectIncremental:
    """A persistent Quick compiler and relinker for one output per worker."""
    def __init__(self, adapter):
        self.adapter = adapter

    def __call__(self, objects, entry):
        worker = _Worker(self.adapter)
        try:
            return worker.build(objects, entry)
        except Exception:
            worker.close()
            raise

    def update(self, objects, entry, previous, changed, removed):
        worker = previous.worker
        if worker.proc.poll() is not None or worker.sequence != previous.sequence:
            return None
        try:
            return worker.build(objects, entry, previous)
        except ConnectionError:
            worker.close()
            return None
