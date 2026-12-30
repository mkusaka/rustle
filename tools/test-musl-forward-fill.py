"""Run optimized byte-fill regressions on small thread stacks with static musl."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main(compiler, plugin):
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    source = Path(__file__).resolve().with_name("test-forward-fill.rs")
    for arch, triple in (("aarch64", "aarch64"), ("riscv64", "riscv64gc")):
        target = f"{triple}-unknown-linux-musl"
        native = f"host: {triple}-unknown-linux-" in report
        linker = "gcc" if native else f"{arch}-linux-gnu-gcc"
        runner = [] if native else [f"qemu-{arch}"]
        with tempfile.TemporaryDirectory() as tmp:
            opts = dict(cwd=tmp, env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"), timeout=180)
            for level in (2, 3):
                subprocess.run([compiler, "--target", target, f"-Zcodegen-backend={plugin}",
                                "--edition=2024", "-Ccodegen-units=1", f"-Copt-level={level}",
                                "-Clink-self-contained=yes", "-Ctarget-feature=+crt-static",
                                f"-Clinker={linker}", "-Clink-arg=-fuse-ld=bfd", source, "-o", "probe"],
                               check=True, **opts)
                headers = subprocess.check_output(["readelf", "-lWd", "probe"], **opts)
                if b"INTERP" in headers or b"NEEDED" in headers:
                    raise SystemExit(f"{target} produced a dynamic executable")
                subprocess.run([*runner, "./probe"], check=True, **opts)
                print(f"{target} O{level} small-stack fill and partial-write checks passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
