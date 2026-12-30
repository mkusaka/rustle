"""Run the shared GNU C variadic record tests on AAPCS64."""
from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    probe = runpy.run_path(str(Path(__file__).with_name("test-riscv64-varargs-ffi.py")))
    probe["main"](Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve(strict=True), "aarch64")
