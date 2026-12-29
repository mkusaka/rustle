"""Validate optional GNU libasan access callbacks without printing addresses."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

compiler, backend = (Path(x).resolve(strict=True) for x in sys.argv[1:])
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C",
           ASAN_OPTIONS="detect_leaks=0:exitcode=87:halt_on_error=1")
flags = ["-Zsanitizer=address", "-Zexternal-clangrt",
         "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state"]
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", source]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, capture_output=True, timeout=120)

    for invalid in (flags[:-1], flags[::2], [*flags, "-Zsanitizer-recover=memory"],
                    [*flags, "-Ctarget-feature=+crt-static"]):
        result = run(*cmd, *invalid, "--emit=obj", "-o", "bad.o")
        if (not result.returncode or b"internal compiler error" in result.stderr
                or (Path(tmp) / "bad.o").exists()):
            raise SystemExit("Expected a diagnostic for the unsupported address configuration")
    for level in (0, 3):
        result = run(*cmd, *flags, f"-Copt-level={level}", "-o", "probe")
        if result.returncode:
            raise SystemExit(f"Failed to compile libasan probe at level {level}")
        if b"libasan.so" not in run("readelf", "-d", "probe").stdout:
            raise SystemExit("Expected a dynamic libasan dependency")
        if run("./probe").returncode:
            raise SystemExit("Clean and exempted accesses must succeed")
        for mode in ("read", "write"):
            report = run("./probe", mode)
            if (report.returncode != 87 or b"AddressSanitizer: use-after-poison" not in report.stderr
                    or f"{mode.upper()} of size 8".encode() not in report.stderr):
                raise SystemExit(f"Expected an 8-byte {mode} report at level {level}")
        recovered = run(*cmd, *flags, "-Zsanitizer-recover=address", f"-Copt-level={level}", "-o", "recover")
        if recovered.returncode:
            raise SystemExit(f"Failed to compile recovering libasan probe at level {level}")
        for mode in ("read", "write"):
            report = subprocess.run(["./recover", mode], cwd=tmp, capture_output=True, timeout=120,
                                    env=dict(env, ASAN_OPTIONS="detect_leaks=0:halt_on_error=0"))
            if (report.returncode or report.stderr.count(b"ERROR: AddressSanitizer: use-after-poison") != 1
                    or f"{mode.upper()} of size 8".encode() not in report.stderr):
                raise SystemExit(f"Expected one recoverable {mode} report at level {level}")
        print(f"Verified libasan clean, exempt, fatal and recoverable accesses at level {level}")
