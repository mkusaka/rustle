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
    guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-L", guest_lib]
    source = Path(__file__).with_suffix(".rs").resolve()
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    with tempfile.TemporaryDirectory() as tmp:
        def compile_probe(backend, level):
            subprocess.run([compiler, source, "--edition=2024", "--target", target,
                            f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                            "-Ccodegen-units=1", "-Clinker=" + linker, "-Clink-arg=-fuse-ld=bfd",
                            "-o", "numbers"], check=True, cwd=tmp, env=env, timeout=300)

        def run(*args):
            return subprocess.check_output([*runner, "./numbers", *args], cwd=tmp, timeout=180)

        # The pinned LLVM backend misextends negative f16 -> i128 at O0
        # and quiets signaling f16 NaNs in scalar copysign at O3. Verify
        # each independent reference where it honors the bit-level contract.
        compile_probe("llvm", 0)
        run("bits")
        references = {0: (run("math"), run("half"))}
        compile_probe("llvm", 3)
        references[3] = (run("math"), run("half"))
        expected = run().splitlines()
        if len(expected) != 1024:
            raise SystemExit("unexpected number of AArch64 reference rows")
        for level in (0, 3):
            compile_probe(plugin, level)
            run("bits")
            # Fifteen operations per lane, with the last f16 vector padded to five lanes.
            math_size = 15 * (65540 * 2 + 8193 * (4 + 8))
            # Seven vector operations, four reductions and eight integer casts per vector.
            half_size = 13108 * ((7 * 5 + 4) * 2 + 5 * 2 * (1 + 2 + 4 + 8))
            for (name, size), reference in zip((("math", math_size), ("half", half_size)),
                                                references[level], strict=True):
                result = run(name)
                if len(result) != size or len(reference) != size:
                    raise SystemExit(f"incorrect AArch64 SIMD {name} output length at O{level}")
                if result != reference:
                    offset = next(i for i, (x, y) in enumerate(zip(result, reference)) if x != y)
                    raise SystemExit(f"AArch64 SIMD {name} mismatch at O{level}, byte {offset}")
            actual = run().splitlines()
            for a, b in zip(expected, actual, strict=True):
                if a != b:
                    raise SystemExit(f"AArch64 numeric mismatch at O{level}: {a!r} != {b!r}")
            print(f"AArch64 O{level}: binary16 sign bits, casts, fused rounding, SIMD math and {len(actual)} SIMD/cast rows passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
