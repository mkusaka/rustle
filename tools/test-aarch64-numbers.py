"""Compare Rust arithmetic, SIMD and saturating casts on AArch64 GNU/Linux."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    linker = "gcc" if native else "aarch64-linux-gnu-gcc"
    runner = [] if native else ["qemu-aarch64", "-L", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu")]
    source = Path(__file__).with_suffix(".rs").resolve()
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    with tempfile.TemporaryDirectory() as tmp:
        def compile_probe(backend, level):
            subprocess.run([compiler, source, "--edition=2024", "--target", target,
                            f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                            "-Ccodegen-units=1", "-Clinker=" + linker, "-Clink-arg=-fuse-ld=bfd",
                            "-o", "numbers"], check=True, cwd=tmp, env=env, timeout=300)

        def run(*args):
            return subprocess.check_output([*runner, "./numbers", *args], cwd=tmp, timeout=180).splitlines()

        # The pinned LLVM backend misextends negative f16 -> i128 at O0
        # and quiets signaling f16 NaNs in scalar copysign at O3. Verify
        # each independent reference where it honors the bit-level contract.
        compile_probe("llvm", 0)
        run("bits")
        compile_probe("llvm", 3)
        expected = run()
        if len(expected) != 1024:
            raise SystemExit("unexpected number of AArch64 reference rows")
        for level in (0, 3):
            compile_probe(plugin, level)
            run("bits")
            actual = run()
            for a, b in zip(expected, actual, strict=True):
                if a != b:
                    raise SystemExit(f"AArch64 numeric mismatch at O{level}: {a!r} != {b!r}")
            print(f"AArch64 O{level}: binary16 sign bits, casts, fused rounding and {len(actual)} SIMD/cast rows passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
