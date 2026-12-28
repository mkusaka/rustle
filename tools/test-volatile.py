"""Verify optimized volatile operations by inspecting object code as well as values."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).with_suffix(".rs").resolve()
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    binary = Path(tmp) / "volatile"
    obj = Path(tmp) / "volatile.o"
    for opt in ("0", "3"):
        subprocess.run(
            [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
             "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
             "-Ccodegen-units=1", f"-Copt-level={opt}", f"--emit=obj={obj},link={binary}", source],
            cwd=tmp, env=env, check=True)
        subprocess.run([binary], cwd=tmp, env=env, check=True, timeout=30)
        if opt == "3":
            # An unused load and a repeated load/store are semantically
            # observable even if ordinary RAM returns the same values.
            dump = subprocess.check_output(["objdump", "-d", "-Mintel", obj], text=True)
            for label, expected in (("discard", 1), ("unaligned", 1), ("repeat", 2), ("writes", 2)):
                body = dump.partition(f"<volatile_{label}>:")[2].partition("\n\n")[0]
                calls = len(re.findall(r"\bcallq?\s", body))
                if calls != expected:
                    raise SystemExit(f"volatile_{label} emitted {calls} calls, expected {expected}")
                # The inline-asm wrappers transfer one word between the
                # supplied address and private scratch. No wider access.
                blocks = [block for block in dump.split("\n\n")
                          if f"<volatile_{label}__inline_asm_" in block.split("\n")[0]]
                for block in blocks:
                    if (block.count("eax,DWORD PTR [rsi]") != 1
                            or block.count("DWORD PTR [rdi],eax") != 1):
                        raise SystemExit(f"unexpected volatile_{label} access width")
                if len(blocks) != expected:
                    raise SystemExit(f"missing volatile_{label} access wrappers")
