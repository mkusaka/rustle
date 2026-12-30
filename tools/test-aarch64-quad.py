"""Compare binary16 math, binary128 arithmetic and rounding on AArch64 with the pinned LLVM backend."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main(compiler, plugin, triple):
    musl = triple.endswith("-musl")
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60).splitlines()
    native = f"host: {triple}" in report or (musl and "host: aarch64-unknown-linux-gnu" in report)
    prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-L", prefix]
    gcc = "gcc" if native else "aarch64-linux-gnu-gcc"
    flags = [compiler, "--target", triple, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    if musl:
        flags.append("-Clink-self-contained=yes")
        runner = [] if native else ["qemu-aarch64"]
    source = Path(__file__).with_suffix(".rs").resolve()
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=300)
        for level in (0, 3):
            def run(backend):
                subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                source, "-o", "quad"], check=True, **opts)
                if musl and b"INTERP" in subprocess.check_output(["readelf", "-lW", "quad"], **opts):
                    raise SystemExit("expected a statically linked musl executable")
                return subprocess.check_output([*runner, "./quad"], **opts)

            expected = run("llvm")
            actual = run(plugin)
            arithmetic = 2048 * 23
            math = 0 if musl else 512 * 30
            half = 65536 * 29
            quad_bytes = (arithmetic + math) * 16
            if len(expected) != quad_bytes + half * 2 or len(actual) != len(expected):
                raise SystemExit(f"{triple} O{level}: unexpected floating-point output size")
            if expected != actual:
                offset = next(i for i, (x, y) in enumerate(zip(expected, actual)) if x != y)
                if offset < arithmetic * 16:
                    group, width = "binary128 arithmetic", 16
                    pair, op = divmod(offset // width, 23)
                elif offset < quad_bytes:
                    group, width = "binary128 math", 16
                    pair, op = divmod(offset // width - arithmetic, 30)
                else:
                    group, width = "binary16 math", 2
                    pair, op = divmod((offset - quad_bytes) // width, 29)
                first = offset - offset % width
                want = expected[first:first + width].hex()
                got = actual[first:first + width].hex()
                raise SystemExit(f"{triple} O{level}: {group} pair {pair} op {op}, {want} != {got}")
            detail = f" and {math} math" if math else ""
            print(f"{triple} O{level}: {arithmetic} binary128 arithmetic{detail}, {half} binary16 math results passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl"),
                        default="aarch64-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)
