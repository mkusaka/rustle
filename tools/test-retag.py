"""Link instrumented MIR to a separately compiled, uninstrumented observer."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler = Path(sys.argv[1]).resolve(strict=True)
backend = "llvm" if sys.argv[2] == "--llvm-control" else Path(sys.argv[2]).resolve(strict=True)
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
flags = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cpanic=abort",
         "-Ccodegen-units=1", source]


def expected(level, precise):
    # Pinned stock rustc traces. Register vs memory placement depends on
    # backend storage choices. Both hooks must run and agree on the payload.
    return [
        "8:11", "8:10",
        "16:1:im4-4" if precise else "16:1",
        "8:11", "8:8", "8:9", "8:8", "8:8",
        "24:9", *(["8:8"] * 6),
        *(["8:9"] * (3 if level == 0 else 0)),  # black_box argument before MIR inlining
        "8:9", "8:8",
        "16:1:im8-4:pin8-4" if precise else "16:1:pin0-16",
        "0:9", "8:15", "8:14", "8:11", "8:9", "8:8",
        "8:9", "8:8", "8:8",  # argument, launder, strip
    ]


with tempfile.TemporaryDirectory() as tmp:
    build = [*flags, "--crate-name=retag_fixture", "--crate-type=lib", "--emit=obj",
             "-o", "probe.o"]
    subprocess.run(build, cwd=tmp, env=env, check=True)
    symbols = subprocess.check_output(["gcc-nm", "-u", "probe.o"], cwd=tmp, text=True)
    if "__rust_retag_" in symbols:
        raise SystemExit("Unexpected retag call without instrumentation")
    for level in (0, 3):
        for precise in (True, False):
            mode = "-Zcodegen-emit-retag" + ("" if precise else "=no-precise-im,no-precise-pin")
            subprocess.run([*build, mode, f"-Copt-level={level}"], cwd=tmp, env=env, check=True)
            subprocess.run([*flags, "--cfg", "observer", "--crate-name=retag_observer",
                            "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                            "-Clink-arg=probe.o", "-o", "probe"], cwd=tmp, env=env, check=True)
            trace = subprocess.check_output(["./probe"], cwd=tmp, text=True).splitlines()
            if trace != expected(level, precise):
                raise SystemExit(f"Unexpected retag trace at opt-level={level}, {mode}: {trace}")
