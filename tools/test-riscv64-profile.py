"""Check RV64 Linux native coverage, tracing and both PGO inputs."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    probe = runpy.run_path(str(Path(__file__).with_name("test-arm-instrumentation.py")))
    probe["cli"]("riscv64")
