"""One-shot Rattle MirFile reference pipeline. No proof is requested or produced."""
from io import BytesIO
import subprocess
import tarfile

from .codegen import source


class Verified:
    def __init__(self, binary, baseline=False):
        self.binary = binary
        self.baseline = baseline

    def invoke(self, data, *args):
        result = subprocess.run([self.binary, *args], input=data, capture_output=True)
        if result.returncode:
            raise ValueError(f"verified {args[0]} failed: " +
                             result.stderr[:4096].decode(errors="replace"))
        return result.stdout

    def mir(self, text):
        payload = text.encode()
        stream = BytesIO()
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            info = tarfile.TarInfo("app.rt")
            info.size = len(payload)
            archive.addfile(info, BytesIO(payload))
        return self.invoke(stream.getvalue(), "mir", "app=app.rt")

    def compile(self, mir):
        options = ["--baseline"] if self.baseline else []
        return self.invoke(mir, "compile", "--unproved", *options)

    def __call__(self, objects, entry):
        return self.compile(self.mir(source(objects, entry)))
