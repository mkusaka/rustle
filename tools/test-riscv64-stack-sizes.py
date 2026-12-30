"""Measure RV64 ELF frame sizes with the same SP sampler as AArch64."""
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    probe = runpy.run_path(str(Path(__file__).with_name("test-aarch64-stack-sizes.py")))
    probe["main"](*(Path(a).resolve(strict=True) for a in sys.argv[1:]), arch="riscv64")
