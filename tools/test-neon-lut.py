"""Check AArch64 packed two- and four-bit table indices with an integer model."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def model():
    # (index bits, table element bytes, legal lane count) in fixture order.
    shapes = ((2, 1, 2), (2, 1, 2), (2, 2, 4), (2, 2, 4),
              (2, 1, 4), (2, 1, 4), (2, 2, 8), (2, 2, 8),
              (4, 1, 1), (4, 1, 2), (4, 2, 2), (4, 2, 4))
    expected = bytearray()
    for n in range(256):
        table = bytes((i + n) & 255 for i in range(32))
        packed = int.from_bytes(bytes((i * 73 + n) & 255 for i in range(16)), "little")
        for bits, width, count in shapes:
            for j in range(count * 16 // width):
                index = (packed >> (bits * j)) & ((1 << bits) - 1)
                start = index * width
                expected.extend(table[start:start + width])
    return expected


def main(compiler, plugin):
    source = Path(__file__).resolve().with_suffix(".rs")
    expected = model()
    prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    with tempfile.TemporaryDirectory() as folder:
        for level in (0, 3):
            for backend in ("llvm", plugin):
                subprocess.run([compiler, "--edition=2024", "--target=aarch64-unknown-linux-gnu",
                                "-Clinker=aarch64-linux-gnu-gcc", "-Clink-arg=-fuse-ld=bfd",
                                "-Zunstable-options", "-Clinker-features=-lld", f"-Copt-level={level}",
                                f"-Zcodegen-backend={backend}", source, "-o", "probe"],
                               cwd=folder, timeout=180, check=True)
                output = subprocess.check_output(["qemu-aarch64", "-cpu", "max", "-L", prefix, "./probe"],
                                                 cwd=folder, timeout=60)
                if len(output) != len(expected):
                    raise SystemExit(f"Wrong LUT output size for {backend} O{level}: {len(output)}")
                if output != expected:
                    offset = next(i for i, (a, b) in enumerate(zip(output, expected)) if a != b)
                    raise SystemExit(f"LUT mismatch for {backend} O{level} at byte {offset}")
            print(f"AArch64 O{level} passed 45 LUTI2/LUTI4 forms and 256 input sets")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
