"""Run the shared GNU C variadic record tests on AAPCS64."""
from pathlib import Path
import runpy


if __name__ == "__main__":
    probe = runpy.run_path(str(Path(__file__).with_name("test-riscv64-varargs-ffi.py")))
    probe["cli"]("aarch64")
