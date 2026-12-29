"""Build the two pinned Rattle tools under an isolated search path and loader trace."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parent
NATIVE = runpy.run_path(str(TOOLS / "audit-native.py"))
RUST_TOOLS = {"rustc", "cargo", "rustdoc", "rustup"}
NATIVE_TOOLS = {"cc", "c++", "gcc", "g++", "as", "ld", "ld.bfd", "collect2", "cc1", "cc1plus"}


def check_trace(logs):
    # Static Rattle images have no loader. Require a trace from the
    # dynamically linked shell that launched each build.
    shell = False
    for path in logs.glob("loader.*"):
        with path.open(errors="replace") as lines:
            for line in lines:
                if "calling init:" in line:
                    library = line.split("calling init:", 1)[1].strip().rsplit("/", 1)[-1]
                    if library.startswith(NATIVE["LLVM_LIBS"]):
                        sys.exit("Unexpected LLVM library in Rattle bootstrap")
                if "initialize program:" in line:
                    tool = line.split("initialize program:", 1)[1].strip().rsplit("/", 1)[-1]
                    shell |= tool == "bash"
                    if tool in RUST_TOOLS or tool in NATIVE_TOOLS or NATIVE["llvm_program"](tool):
                        sys.exit("Unexpected compiler in Rattle bootstrap")
    if not shell:
        sys.exit("Missing Rattle bootstrap loader trace")


def build(work, source):
    if os.pathsep in str(work):
        sys.exit("Rattle bootstrap directory cannot contain a PATH separator")
    guard = work / "guard"
    NATIVE["guard_path"](guard)
    home = work / "home"
    home.mkdir(mode=0o700)
    env = {key: os.environ[key] for key in ("JOBS", "RUSTLE_FULL_RESERVE") if key in os.environ}
    env.update(HOME=str(home), TMPDIR=str(work), LC_ALL="C", LD_DEBUG="libs",
               RUSTLE_RATTLE=str(work / "rattle-x86_64-linux/rattle"),
               PATH=os.pathsep.join(map(str, (guard, work / "antt-x86_64-linux", work / "bin"))))
    for script, output in (("build-verified.sh", "verified"),
                           ("build-mir-adapter.sh", "rustle-mir-adapter")):
        with tempfile.TemporaryDirectory(dir=work) as directory:
            logs = Path(directory)
            env["LD_DEBUG_OUTPUT"] = str(logs / "loader")
            result = subprocess.run([TOOLS / script, source, work / output], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            if (guard / "called").exists() or (guard / "llvm-called").exists():
                sys.exit("Unexpected compiler fallback in Rattle bootstrap")
            check_trace(logs)
            if result.returncode:
                sys.exit(f"Rattle bootstrap failed while building {output}")


if __name__ == "__main__":
    try:
        build(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve(strict=True))
    except (IndexError, OSError, ValueError):
        sys.exit("Could not run isolated Rattle bootstrap")
