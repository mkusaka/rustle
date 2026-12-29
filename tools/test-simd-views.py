"""Check the view fold at an actual SSE2 call site and its instrumentation guards."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as directory:
    for extra in ([], ["-Zinstrument-mcount"], ["-Cno-prepopulate-passes"]):
        emit = "obj" if extra else "obj,link"
        subprocess.run([compiler, source, f"-Zcodegen-backend={backend}", "--edition=2024",
                        "--crate-name=simd_views", "-Copt-level=3", "-Ccodegen-units=1",
                        "-Cpanic=abort", "-Clinker=gcc", "-Clinker-features=-lld",
                        "-Clink-arg=-fuse-ld=bfd", f"--emit={emit}", *extra],
                       cwd=directory, env=env, check=True)
        if not extra:
            subprocess.run([Path(directory) / "simd_views"], env=env, check=True, timeout=30)
        text = subprocess.check_output(
            ["objdump", "-drC", "--disassemble=view_mask", "simd_views.o"],
            cwd=directory, text=True)
        if "simd_views::as_i8x16" not in text:
            raise SystemExit(f"Missing non-identity call under {extra}")
        if ("as_m128i" in text) != bool(extra):
            raise SystemExit(f"Unexpected core SIMD view call lowering under {extra}")
        if "-Zinstrument-mcount" in extra and "mcount" not in text:
            raise SystemExit("Missing instrumentation at the SIMD caller")
        if not extra:
            for name in ("mask_any", "mask_all"):
                body = subprocess.check_output(
                    ["objdump", "-drC", f"--disassemble={name}", "simd_views.o"],
                    cwd=directory, text=True)
                if body.count("pmovmskb") != 1:
                    raise SystemExit(f"Expected one packed mask extraction in {name}")
            copy = subprocess.check_output(
                ["objdump", "-drC", "--disassemble=copy_104", "simd_views.o"],
                cwd=directory, text=True)
            if "%xmm" not in copy or "memcpy" in copy:
                raise SystemExit("Expected inline SIMD copy for a byte-aligned array")

        for name in ("copy_zero", "copy_3", "copy_16", "copy_31", "copy_32",
                     "copy_64", "copy_words", "copy_65", "copy_dynamic"):
            body = subprocess.check_output(
                ["objdump", "-drC", f"--disassemble={name}", "simd_views.o"],
                cwd=directory, text=True)
            if f"<{name}>:" not in body:
                raise SystemExit(f"Missing copy probe {name}")
            fallback = name in ("copy_65", "copy_dynamic") or "-Cno-prepopulate-passes" in extra
            if name == "copy_zero" and not fallback and "memcpy" in body:
                raise SystemExit("Unexpected memcpy for a zero-length copy")
            if name != "copy_zero" and ("memcpy" in body) != fallback:
                raise SystemExit(f"Unexpected memcpy lowering for {name} under {extra}")
            if not fallback and name not in ("copy_zero", "copy_3") and "%xmm" not in body:
                raise SystemExit(f"Missing XMM copy in {name} under {extra}")

    shuffle = source.with_name("test-simd-shuffle.rs")
    binary = Path(directory) / "shuffle"
    cmd = [compiler, shuffle, f"-Zcodegen-backend={backend}", "--edition=2024",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
    for level in ("0", "3"):
        subprocess.run([*cmd, "-Copt-level=" + level, "-o", binary],
                       cwd=directory, env=env, check=True)
        subprocess.run([binary], cwd=directory, env=env, check=True, timeout=30)
    failure = subprocess.run([*cmd, "--cfg", "bad_index", "--emit=obj"],
                             cwd=directory, env=env, text=True, capture_output=True)
    if (failure.returncode != 1 or "SIMD shuffle index 4294967295 out of range 0..16" not in failure.stderr
            or "panicked at" in failure.stderr or "internal compiler error" in failure.stderr):
        raise SystemExit("Expected an out-of-range SIMD selector diagnostic")
