"""Check GNU/Linux caller PCs and exclusions using real glibc mcount and GNU gprof."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main(compiler, plugin, arch="aarch64"):
    marker = "rv64" if arch == "riscv64" else arch
    target = "riscv64gc-unknown-linux-gnu" if arch == "riscv64" else "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if f"(rustle-{marker}-mcount-v1)" not in report.split():
        raise SystemExit(f"Expected {arch} mcount support")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = f"{arch}-linux-gnu-"
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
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
            raise SystemExit(f"Unexpected {arch} _mcount reference")
        bad = run(*rustc, "-Zinstrument-mcount=fentry", "--emit=obj=bad.o", check=False)
        if bad.returncode != 1 or "fentry" not in bad.stderr:
            raise SystemExit(f"Expected unsupported {arch} fentry diagnostic")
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
                    raise SystemExit(f"Incorrect {arch} gprof count at -O{level}: {name}\n{profile}")
    print(f"{arch} GNU mcount: profiled calls and exclusions passed at opt-level 0 and 3")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
