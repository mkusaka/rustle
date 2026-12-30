"""Exercise RV64 libgcc TLS descriptors and weak function imports."""
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    for probe in ("test-emutls.py", "test-available.py"):
        subprocess.run([sys.executable, Path(__file__).with_name(probe),
                        *sys.argv[1:], "riscv64gc-unknown-linux-gnu"], check=True)
        print(f"RV64 {probe} passed", flush=True)
