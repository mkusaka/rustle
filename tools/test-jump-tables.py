"""Check both switch paths, full-width keys and the jump-table opt-out."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")

with tempfile.TemporaryDirectory() as directory:
    binary = Path(directory) / "probe"
    for level in ("0", "3"):
        for tables in ("yes", "no"):
            subprocess.run([compiler, source, f"-Zcodegen-backend={backend}", "--edition=2024",
                            "-Ccodegen-units=1", "-Clinker=gcc", "-Clinker-features=-lld",
                            "-Clink-arg=-fuse-ld=bfd", f"-Copt-level={level}", f"-Cjump-tables={tables}",
                            "-o", binary], cwd=directory, env=env, check=True, timeout=60)
            subprocess.run([binary], cwd=directory, env=env, check=True, timeout=30)
            for name in ("switch_byte", "switch_asm", "switch_wide"):
                code = subprocess.check_output(["objdump", "-d", f"--disassemble={name}", binary],
                                               env=env, text=True)
                if f"<{name}>:" not in code:
                    raise SystemExit(f"Missing {name} at opt-level {level}")
                indirect = bool(re.search(r"\bjmpq?\s+\*", code))
                if indirect != (tables == "yes" and name != "switch_wide"):
                    raise SystemExit(f"Unexpected branch in {name} at opt-level {level}, tables={tables}")
