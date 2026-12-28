"""Exercise staged codegen before publishing a compiler or standalone backend."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

tools = Path(__file__).resolve().parent
compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
subprocess.run([sys.executable, tools / "check-intrinsics.py", "--verify", compiler, backend],
               env=env, check=True)
cmd = [compiler, f"-Zcodegen-backend={backend}"]
with tempfile.TemporaryDirectory() as directory:
    def rustc(*args):
        return subprocess.run([*cmd, *args], env=env, cwd=directory, check=True,
                              text=True, stdout=subprocess.PIPE).stdout

    for flags, enabled, disabled in (
        ("+avx2", ("sse4.2", "avx", "avx2"), ()),
        ("+avx2,-avx2", ("avx",), ("avx2",)),
        ("+sse4.2,-sse4.1", ("ssse3",), ("sse4.1", "sse4.2")),
    ):
        cfg = rustc("-Ctarget-feature=" + flags, "--print", "cfg").splitlines()
        for feature in (*enabled, *disabled):
            if (f'target_feature="{feature}"' in cfg) != (feature in enabled):
                raise SystemExit(f"Incorrect cfg for {feature} with {flags}")
    binary = Path(directory) / "varargs"
    for source in ("test-varargs.rs", "test-va-list.rs"):
        for level in ("0", "3"):
            rustc("--edition=2024", "-Clinker=gcc", "-Clinker-features=-lld",
                  "-Clink-arg=-fuse-ld=bfd", "-Copt-level=" + level,
                  tools / source, "-o", binary)
            subprocess.run([binary], env=env, check=True, timeout=30)
