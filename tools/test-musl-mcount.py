"""Check the Linux musl mcount ABI with a static user-supplied collector."""
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import tempfile


COLLECTOR = """
extern int printf(const char *, ...);
static struct { unsigned long caller, callee; } calls[4096];
static unsigned count;

void HOOK(unsigned long caller) {
    if (count < 4096) {
        calls[count].caller = caller;
        calls[count].callee = (unsigned long)__builtin_return_address(0);
    }
    count++;
}

void dump_mcount(void) {
    if (count > 4096) __builtin_trap();
    for (unsigned i = 0; i < count; i++)
        printf("%lx %lx\\n", calls[i].caller, calls[i].callee);
}
"""


def main(compiler, plugin):
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    source = Path(__file__).resolve().with_name("mcount-test.rs")
    for arch, triple, hook in (("aarch64", "aarch64", "_mcount"), ("riscv64", "riscv64gc", "mcount")):
        target = f"{triple}-unknown-linux-musl"
        native = f"host: {triple}-unknown-linux-" in report
        prefix = "" if native else f"{arch}-linux-gnu-"
        runner = [] if native else [f"qemu-{arch}"]
        with tempfile.TemporaryDirectory() as tmp:
            def run(*args):
                return subprocess.check_output(args, cwd=tmp, text=True, timeout=180,
                                               env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"))

            Path(tmp, "collector.c").write_text(COLLECTOR)
            run(prefix + "gcc", "-O2", "-ffreestanding", f"-DHOOK={hook}", "-c", "collector.c")
            flags = [compiler, "--target", target, f"-Zcodegen-backend={plugin}",
                     "--edition=2024", "-Ccodegen-units=1", "--cfg=musl_mcount",
                     "-Clink-self-contained=yes", "-Ctarget-feature=+crt-static",
                     "-Crelocation-model=static", "-Clinker=" + prefix + "gcc",
                     "-Clink-arg=-fuse-ld=bfd", source]
            run(*flags, "-Zinstrument-mcount=no", "--emit=obj=plain.o")
            if hook in run(prefix + "nm", "-u", "plain.o").split():
                raise SystemExit(f"{target} unexpected {hook} reference")
            for level in (0, 3):
                run(*flags, f"-Copt-level={level}", "-Zinstrument-mcount=yes",
                    "-Zpre-link-arg=collector.o", "-o", "probe")
                headers = run("readelf", "-lWd", "probe")
                if "INTERP" in headers or "NEEDED" in headers:
                    raise SystemExit(f"{target} produced a dynamic executable")
                spans = {}
                for row in run(prefix + "nm", "-S", "probe").splitlines():
                    fields = row.split()
                    if len(fields) == 4 and fields[3] in ("profiled", "opted_in", "opted_out", "untouched", "mcount_driver"):
                        start, size = (int(v, 16) for v in fields[:2])
                        spans[fields[3]] = range(start, start + size)
                if len(spans) != 5:
                    raise SystemExit(f"{target} missing test functions: {spans}")
                calls = Counter()
                for line in run(*runner, "./probe").splitlines():
                    caller, callee = (int(v, 16) for v in line.split())
                    for name, span in spans.items():
                        if name != "mcount_driver" and callee in span:
                            if caller not in spans["mcount_driver"]:
                                raise SystemExit(f"{target} {name} wrong caller PC: {caller:x}")
                            calls[name] += 1
                if calls != {"profiled": 37, "opted_in": 37}:
                    raise SystemExit(f"{target} O{level} incorrect {hook} counts: {calls}")
                print(f"{target} O{level} {hook} caller PCs and exclusions passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
