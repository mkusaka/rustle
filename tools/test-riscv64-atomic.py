"""Check explicit GNU libatomic linkage and RV64 wide atomic operations."""
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).resolve().with_name("test-atomic128.rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
native = platform.machine() == "riscv64"
linker = "gcc" if native else "riscv64-linux-gnu-gcc"
prefix = env.get("QEMU_RISCV64_LD_PREFIX") or env.get("QEMU_LD_PREFIX") or "/usr/riscv64-linux-gnu"
runner = [] if native else ["qemu-riscv64", "-L", prefix]

with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / "atomic"
    args = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
            "--target=riscv64gc-unknown-linux-gnu", f"-Clinker={linker}",
            "-Clink-arg=-fuse-ld=bfd", "--cfg=rustle_libatomic", source, "-o", exe]
    # An rlib or standalone object can leave the choice of runtime to the
    # final consumer. Neither operation may panic in instruction selection.
    obj = Path(tmp) / "atomic.o"
    subprocess.run([*args[:-2], "--emit=obj", "-Ccodegen-units=1", "-o", obj],
                   cwd=tmp, env=env, check=True)
    if "__atomic_compare_exchange_16" not in subprocess.check_output(["nm", "-u", obj], text=True):
        raise RuntimeError("missing runtime reference in the standalone object")
    for opt in ("0", "3"):
        subprocess.run([*args, "-latomic", f"-Copt-level={opt}"], cwd=tmp, env=env, check=True)
        symbols = subprocess.check_output(["readelf", "--dyn-syms", "--wide", exe], text=True)
        if "__atomic_compare_exchange_16" not in symbols:
            raise RuntimeError("missing 16-byte compare-exchange import")
        subprocess.run([*runner, exe], cwd=tmp, env=env, check=True, timeout=90)
        print(f"RV64 GNU libatomic operations and four-thread contention passed at O{opt}")
