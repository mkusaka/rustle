"""Exercise RV64 CLIF LTO including mismatched floating-point ABIs."""
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    main = runpy.run_path(str(Path(__file__).with_name("test-aarch64-lto.py")))["main"]
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]), rv64=True)
