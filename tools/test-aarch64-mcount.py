"""Check AArch64 caller PCs and exclusions using real glibc mcount and GNU gprof."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if "(rustle-aarch64-mcount-v1)" not in report:
        raise SystemExit("Expected ARM64 mcount support")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        runner = ["qemu-aarch64", "-L", os.environ.get("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu")]
    source = Path(__file__).resolve().with_name("mcount-test.rs")
    rustc += ["--target=" + target, "--edition=2024", "-Ccodegen-units=1",
              "-Clinker=" + prefix + "gcc", "-Clink-arg=-fuse-ld=bfd", source]
    env = dict(os.environ, LC_ALL="C")
    env.pop("GMON_OUT_PREFIX", None)
    with tempfile.TemporaryDirectory() as work:
        def run(*args, check=True):
            return subprocess.run(args, cwd=work, env=env, check=check, timeout=180, text=True,
                                  stdout=subprocess.PIPE, stderr=None if check else subprocess.PIPE)

        run(*rustc, "-Zinstrument-mcount=no", "--emit=obj=plain.o")
        if "_mcount" in run(prefix + "nm", "-u", "plain.o").stdout.split():
            raise SystemExit("Unexpected ARM64 _mcount reference")
        bad = run(*rustc, "-Zinstrument-mcount=fentry", "--emit=obj=bad.o", check=False)
        if bad.returncode != 1 or "fentry" not in bad.stderr:
            raise SystemExit("Expected unsupported ARM64 fentry diagnostic")
        for level in ("0", "3"):
            (Path(work) / "gmon.out").unlink(missing_ok=True)
            run(*rustc, "-Copt-level=" + level, "-Zinstrument-mcount=yes", "-o", "probe")
            run(*runner, "./probe")
            profile = run(prefix + "gprof", "-b", "-p", "probe", "gmon.out").stdout
            calls = {}
            for line in profile.splitlines():
                columns = line.split()
                if len(columns) == 7 and columns[3].isdigit():
                    calls[columns[-1]] = int(columns[3])
            for name, count in (("profiled", 37), ("opted_in", 37), ("opted_out", 0), ("untouched", 0)):
                if calls.get(name, 0) != count:
                    raise SystemExit(f"Incorrect ARM64 gprof count at -O{level}: {name}\n{profile}")
    print("AArch64 GNU mcount: profiled calls and exclusions passed at opt-level 0 and 3")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
