"""Link page-aligned records and short vectors across two Linux object files."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

TARGETS = {
    "x86_64-unknown-linux-gnu": "x86_64",
    "aarch64-unknown-linux-gnu": "aarch64",
    "riscv64gc-unknown-linux-gnu": "riscv64",
}


def main(compiler, plugin, target):
    source = Path(__file__).resolve().with_name("test-big-simd.rs")
    arch = TARGETS[target]
    host = subprocess.check_output([compiler, "-vV"], text=True, timeout=60).splitlines()
    native = f"host: {target}" in host
    gcc = "gcc" if native else f"{arch}-linux-gnu-gcc"
    runner = [] if native else [f"qemu-{arch}"]
    if runner:
        prefix = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner += ["-L", prefix]
    link = [f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=receiver.o"]
    if arch == "x86_64":
        link.append("-Clinker-features=-lld")
    with tempfile.TemporaryDirectory() as directory:
        opts = dict(cwd=directory, env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=90)
        for level in (0, 3):
            common = [compiler, source, "--target", target, "--edition=2024", "-Cpanic=abort", f"-Copt-level={level}"]
            for role, sender, receiver in (("send", plugin, "llvm"), ("receive", "llvm", plugin)):
                subprocess.run([*common, f"-Zcodegen-backend={receiver}", "--cfg=rustle_receiver",
                                "--crate-type=lib", "--emit=obj", "-Adead-code", "-o", "receiver.o"],
                               check=True, **opts)
                subprocess.run([*common, f"-Zcodegen-backend={sender}", "--cfg=rustle_sender",
                                *link, "-o", "probe"], check=True, **opts)
                subprocess.run([*runner, "./probe"], check=True, **opts)
                print(f"{target} Rustle {role} O{level} passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=TARGETS, default="x86_64-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)
