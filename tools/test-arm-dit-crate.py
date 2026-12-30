"""Build the published constant_time_eq 0.4.2 sources against the staged backend."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

# cargo registry checksum for the dependency used by the ARM64 bootstrap.
DIGEST = "3d52eff69cd5e647efe296129160853a42795992097e8af39800e1060caeea9b"


def main(compiler, plugin, archive):
    arm = "aarch64-unknown-linux-gnu"
    cmd = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*cmd, "-vV"], text=True, timeout=120)
    if "Cranelift version:" not in report or "(rustle-gnu-as-v1)" not in report:
        raise SystemExit("Expected the staged Cranelift backend")
    gcc, runners = "gcc", [[]]
    if f"host: {arm}" not in report:
        gcc = "aarch64-linux-gnu-gcc"
        prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runners = [["qemu-aarch64", "-L", prefix, "-cpu", cpu] for cpu in ("max", "cortex-a53")]
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        with archive.open("rb") as stream:
            if hashlib.sha256(stream.read()).hexdigest() != DIGEST:
                raise SystemExit("Expected the pinned constant_time_eq 0.4.2 crate")
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode="r:gz") as tar:
                tar.extractall(work, filter="data")
        package = work / "constant_time_eq-0.4.2"
        flags = [*cmd, "--target=" + arm, "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd",
                 "--edition=2024", "-Ccodegen-units=1", "-O"]
        crate = ["--crate-name=constant_time_eq", "--cfg", 'feature="std"', package / "src/lib.rs"]

        def compile(*args):
            subprocess.run([*flags, *args], cwd=work, check=True, timeout=180)

        compile(*crate, "--crate-type=lib", "--emit=obj=lib.o,link=libconstant_time_eq.rlib")
        compile(*crate, "--test", "-o", "unit")
        compile("--test", package / "tests/exhaustive.rs", "--extern",
                "constant_time_eq=libconstant_time_eq.rlib", "-o", "exhaustive")
        for runner in runners:
            for probe in ("unit", "exhaustive"):
                subprocess.run([*runner, work / probe, "--test-threads=1"], cwd=work,
                               check=True, timeout=300)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
