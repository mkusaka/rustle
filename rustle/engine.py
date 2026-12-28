"""Keep a real Rattle incremental compiler alive per output."""
import os
from pathlib import Path
import subprocess
import tempfile
from .codegen import source
from .daemon import Linked, Patches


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

    def compile(self, text):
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
        return self.output.read_bytes()


def edits(old, new):
    # Skip matching pages in C before scanning individual byte runs.
    result = []
    for start in range(0, len(old), 4096):
        a, b = old[start:start+4096], new[start:start+4096]
        if a == b:
            continue
        i = 0
        while i < len(a):
            if a[i] == b[i]:
                i += 1
                continue
            j = i + 1
            while j < len(a) and a[j] != b[j]:
                j += 1
            result.append((start+i, b[i:j]))
            i = j
    return result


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
                image = worker.compile(source(objects, entry))
                if not os.path.samestat(os.fstat(before.fileno()), worker.output.stat()):
                    return Linked(image, (worker, image))
        except (FileNotFoundError, BrokenPipeError):
            return None
        if len(image) != len(old):
            return Linked(image, (worker, image))
        return Patches(edits(old, image), (worker, image))
