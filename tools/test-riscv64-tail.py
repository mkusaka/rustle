"""Run the shared C and Rust sibling-call checks for RV64GC Linux."""
from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    probe = runpy.run_path(str(Path(__file__).with_name("test-aarch64-tail.py")))
    probe["main"](*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]), arch="riscv64")
