#!/usr/bin/env python3
"""Check Linux x86-64 SysV variadic interoperability with an independent GCC caller."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

source = Path(__file__).resolve().parent
rustc, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")

with tempfile.TemporaryDirectory() as tmp:
    def run(*args, timeout=120):
        subprocess.run(args, cwd=tmp, env=env, check=True, timeout=timeout)

    # Retain a real C frame on the panic path and emit unwind information.
    subprocess.run(
        ["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fexceptions",
         "-fno-optimize-sibling-calls", "-c", "driver.c", "-o", Path(tmp).resolve() / "driver.o"],
        cwd=source, env=env, check=True, timeout=120)
    for level in ("0", "3"):
        binary = Path(tmp) / "ffi-varargs"
        run(rustc, f"-Zcodegen-backend={backend}", "--edition=2024", "-Clinker=gcc",
            "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=driver.o",
            "-Cpanic=unwind", f"-Copt-level={level}", source / "main.rs", "-o", binary)
        run(binary, timeout=30)

        # Rust compiler-builtins can mask different libgcc conversions.
        run(rustc, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "--emit=obj", "-Cpanic=abort", f"-Copt-level={level}",
            source / "float-casts.rs", "-o", "casts.o")
        run("gcc", "-fuse-ld=bfd", "-O2", "-Wall", "-Wextra", "-Werror",
            source / "float-casts.c", "casts.o", "-lm", "-o", "casts")
        run(Path(tmp) / "casts", timeout=30)

    # Type-check and link both widths even on CI workers without AVX-512.
    flags = [line.split() for line in Path("/proc/cpuinfo").read_text().splitlines()
             if line.startswith("flags")]
    for feature, width in (("avx2", 32), ("avx512f", 64)):
        for case in ("wide", "wide-varargs"):
            run("gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", f"-m{feature}",
                f"-DWIDTH={width}", "-c", source / f"{case}.c", "-o", "wide.o")
            for level in ("0", "3"):
                binary = Path(tmp) / f"{case}-{feature}"
                run(rustc, f"-Zcodegen-backend={backend}", "--edition=2024", "-Clinker=gcc",
                    "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=wide.o",
                    f"-Ctarget-feature=+{feature}", f"-Copt-level={level}",
                    source / f"{case}.rs", "-o", binary)
                if flags and all(feature in cpu for cpu in flags):
                    run(binary, timeout=30)
