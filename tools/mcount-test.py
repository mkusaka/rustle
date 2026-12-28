"""Verify GNU mcount calls and exclusions with the actual glibc profiler."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
env.pop("GMON_OUT_PREFIX", None)
rustc = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
         "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
         Path(__file__).with_suffix(".rs").resolve()]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args, check=True):
        return subprocess.run(args, cwd=tmp, env=env, check=check, timeout=120,
                              text=True, stdout=subprocess.PIPE,
                              stderr=None if check else subprocess.PIPE)

    run(*rustc, "-Zinstrument-mcount=no", "--emit=obj", "-o", "plain.o")
    if "mcount" in run("nm", "-u", "plain.o").stdout.split():
        raise SystemExit("Unexpected mcount reference with profiling disabled")

    for mode in ("fentry", "fentry-record", "fentry-nop-record"):
        result = run(*rustc, f"-Zinstrument-mcount={mode}", "--emit=obj", check=False)
        if not result.returncode or "fentry" not in result.stderr or "support" not in result.stderr:
            raise SystemExit(f"Expected an unsupported instrumentation diagnostic for {mode}")

    profile = Path(tmp) / "gmon.out"
    for level in ("0", "3"):
        profile.unlink(missing_ok=True)
        run(*rustc, f"-Copt-level={level}", "-Zinstrument-mcount=yes", "-o", "probe")
        run("./probe")
        report = run("gprof", "-b", "-p", "probe", "gmon.out").stdout
        calls = {}
        for row in report.splitlines():
            fields = row.split()
            if len(fields) == 7 and fields[3].isdigit():
                calls[fields[-1]] = int(fields[3])
        for function, count in (("profiled", 37), ("opted_in", 37),
                                ("opted_out", 0), ("untouched", 0)):
            if calls.get(function, 0) != count:
                raise SystemExit(f"Incorrect gprof count for {function} at opt-level {level}")
