"""Check exact-size inline fills and libc fallbacks on the staged x86-64 backend."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as directory:
    for extra in ([], ["-Cno-prepopulate-passes"]):
        subprocess.run([compiler, source, f"-Zcodegen-backend={backend}", "--edition=2024",
                        "--crate-name=small_fill", "-Copt-level=3", "-Ccodegen-units=1",
                        "-Cpanic=abort", "-Clinker=gcc", "-Clinker-features=-lld",
                        "-Clink-arg=-fuse-ld=bfd", "--emit=obj,link", *extra],
                       cwd=directory, env=env, check=True, timeout=120)
        subprocess.run([Path(directory) / "small_fill"], env=env, check=True, timeout=30)
        for name in ("repeat_bytes", "fill_zero", "fill_words", "fill_large", "fill_dynamic"):
            body = subprocess.check_output(
                ["objdump", "-drC", f"--disassemble={name}", "small_fill.o"],
                cwd=directory, text=True, timeout=30)
            fallback = bool(extra) or name in ("fill_large", "fill_dynamic")
            if f"<{name}>:" not in body or ("memset" in body) != fallback:
                raise SystemExit(f"Unexpected memset lowering for {name} under {extra}")
            if not fallback and "%xmm" not in body:
                raise SystemExit(f"Missing SIMD fill in {name}")
