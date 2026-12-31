"""Compile and run a sibling Rust probe for AArch64 GNU/Linux and musl."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def run(source, expected, *, emulate=False, levels=(0, 3)):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args()
    compiler = str(args.compiler.resolve(strict=True))
    plugin = str(args.plugin.resolve(strict=True))
    native = "host: aarch64-unknown-linux-gnu" in subprocess.check_output([compiler, "-vV"], text=True)
    linker = "gcc" if native else "aarch64-linux-gnu-gcc"
    runner = []
    if emulate or not native:
        runner = ["qemu-aarch64"]
        if emulate:
            runner.extend(["-cpu", "max"])
        if not native:
            guest = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
            runner.extend(["-L", guest])
    probe = Path(source).resolve().with_suffix(".rs")
    with tempfile.TemporaryDirectory() as cwd:
        for libc in ("gnu", "musl"):
            target = "aarch64-unknown-linux-" + libc
            for level in levels:
                subprocess.run([compiler, probe, "--edition=2024", "--target", target,
                                f"-Zcodegen-backend={plugin}", f"-Copt-level={level}", "-Ccodegen-units=1",
                                f"-Clinker={linker}", "-Clink-arg=-fuse-ld=bfd", "-Zunstable-options",
                                "-Clinker-features=-lld", "-o", "probe"],
                               check=True, cwd=cwd, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
                output = subprocess.check_output([*runner, "./probe"], cwd=cwd, text=True).strip()
                if output != expected:
                    raise AssertionError((target, level, output))
                print(f"{target} O{level}: {output}", flush=True)
