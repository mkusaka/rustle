"""Exercise RV64 target feature listings and cfg."""
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    main = runpy.run_path(str(Path(__file__).with_name("test-aarch64-feature-list.py")))["main"]
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]), rv64=True)
