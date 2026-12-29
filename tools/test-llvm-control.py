"""Exercise the same runtime assertions on an explicit stock LLVM control."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

tools = Path(__file__).resolve().parent
compiler = Path(sys.argv[1]).resolve(strict=True)
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LD_LIBRARY_PATH=str(compiler.parent.parent / "lib"))
cmd = [compiler, "-Zcodegen-backend=llvm", "--edition=2024"]

with tempfile.TemporaryDirectory() as folder:
    def run(args, source=""):
        return subprocess.run(args, cwd=folder, env=env, text=True, input=source,
                              capture_output=True, timeout=120)

    # Neither helper invokes Cargo or reuses products of the staged build.
    runpy.run_path(str(tools / "test-offload-query.py"))["check_launch"](cmd, run)
    print("LLVM OpenMP host launch control passed", flush=True)
    retag = run([sys.executable, tools / "test-retag.py", compiler, "--llvm-control"])
    if retag.returncode:
        raise SystemExit("LLVM retag control failed")
    print("LLVM retag control passed", flush=True)
