"""Check RV64 GNU native coverage, tracing and both PGO inputs."""
from pathlib import Path
import runpy
import sys
import tempfile

if __name__ == "__main__":
    probe = runpy.run_path(str(Path(__file__).with_name("test-arm-instrumentation.py")))
    with tempfile.TemporaryDirectory() as tmp:
        probe["check"](*(Path(p).resolve(strict=True) for p in sys.argv[1:]), Path(tmp).resolve(), arch="riscv64")
