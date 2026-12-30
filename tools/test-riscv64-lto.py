"""Exercise RV64 CLIF LTO including mismatched floating-point ABIs."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    main = runpy.run_path(str(Path(__file__).with_name("test-aarch64-lto.py")))["main"]
    main(rv64=True)
