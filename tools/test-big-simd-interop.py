"""Link and run both directions across an x86-64 Linux SysV object boundary."""
from pathlib import Path
import subprocess
import sys
import tempfile


def main(compiler, plugin):
    source = Path(__file__).resolve().with_name("test-big-simd.rs")
    with tempfile.TemporaryDirectory() as directory:
        def run(*cmd):
            subprocess.run(cmd, check=True, cwd=directory, timeout=90)

        for level in (0, 3):
            common = [compiler, source, "--edition=2024", "-Cpanic=abort", f"-Copt-level={level}"]
            for role, sender, receiver in (("send", plugin, "llvm"), ("receive", "llvm", plugin)):
                run(*common, f"-Zcodegen-backend={receiver}", "--cfg=rustle_receiver",
                    "--crate-type=lib", "--emit=obj", "-Adead-code", "-o", "receiver.o")
                run(*common, f"-Zcodegen-backend={sender}", "--cfg=rustle_sender",
                    "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                    "-Clink-arg=receiver.o", "-o", "probe")
                run("./probe")
                print(f"Rustle {role} O{level} passed")


if __name__ == "__main__":
    main(*(Path(p).resolve(strict=True) for p in sys.argv[1:]))
