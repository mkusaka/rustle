"""Run Rust pointer API checks on AArch64 GNU/Linux and musl."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main(compiler, plugin):
    native = "host: aarch64-unknown-linux-gnu" in subprocess.check_output([compiler, "-vV"], text=True)
    linker = "gcc" if native else "aarch64-linux-gnu-gcc"
    guest = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    source = Path(__file__).resolve().with_suffix(".rs")
    with tempfile.TemporaryDirectory() as cwd:
        for libc in ("gnu", "musl"):
            target = "aarch64-unknown-linux-" + libc
            runner = [] if native else ["qemu-aarch64", "-L", guest]
            for level in (0, 3):
                subprocess.run([compiler, source, "--edition=2024", "--target", target,
                                f"-Zcodegen-backend={plugin}", f"-Copt-level={level}", "-Ccodegen-units=1",
                                f"-Clinker={linker}", "-Clink-arg=-fuse-ld=bfd", "-Zunstable-options",
                                "-Clinker-features=-lld", "-o", "memory"],
                               check=True, cwd=cwd, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
                output = subprocess.check_output([*runner, "./memory"], cwd=cwd, text=True).strip()
                if output != "16 packed records and 880 bulk transfers passed":
                    raise AssertionError((target, level, output))
                print(f"{target} O{level}: {output}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)))
