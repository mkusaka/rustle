"""Exercise the same runtime assertions on an explicit stock LLVM control."""
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

tools = Path(__file__).resolve().parent
compiler = Path(sys.argv[1]).resolve(strict=True)
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LD_LIBRARY_PATH=str(compiler.parent.parent / "lib"))
# The pinned LLVM intrinsic lowering requires fat LTO even in Test mode.
# These flags apply only to this stock compiler's OpenMP control.
cmd = [compiler, "-Zcodegen-backend=llvm", "--edition=2024"]
offload = [*cmd, "-Clto=fat", "-Cembed-bitcode=yes"]

with tempfile.TemporaryDirectory() as folder:
    def run(args, source=""):
        result = subprocess.run(args, cwd=folder, env=env, text=True, input=source,
                              capture_output=True, timeout=120)

        if result.returncode:
            labels = (
                "undefined reference", "__start_llvm_offload_entries", "__stop_llvm_offload_entries",
                "__tgt_target_kernel", "__tgt_target_data_begin_mapper", "__tgt_target_data_end_mapper",
                "verify_calls", "omp_get_num_devices", "omptarget", "multiple definition",
                "cannot find", "relocation", "linking with", "failed to run", "unsupported",
                "LLVM ERROR", "internal compiler error", "panicked at", "not implemented",
                "mismatched types", "offload", "rustc_codegen_llvm", "assertion failed",
                "Unexpected retag trace", "Unexpected retag call", "requires", "not found",
                "not supported", "No such file", "could not find", "LLVM bitcode",
                "linker-plugin-lto", "fat LTO", "lto", "unknown argument", "no matching",
                "lifetime", "non-primitive", "type mismatch", "does not live", "does not implement",
                "type annotations", "region", "intrinsics", "has private", "unexpected",
            )
            print("Control status", result.returncode, [tag for tag in labels if tag in result.stderr],
                  sorted(set(re.findall(r"error\[(E[0-9]{4})\]", result.stderr))), flush=True)
            for line in result.stderr.splitlines():
                if line.startswith("Unexpected retag trace"):
                    print("Observed retags", re.findall(r"'(\d+:\d+(?::(?:im|pin)\d+-\d+)*)'", line))
        return result

    # The integer comparisons use the same declarations and assertions on
    # the staged backend and the pinned LLVM backend.
    for level in (0, 3):
        binary = Path(folder) / "compare"
        if run([*cmd, f"-Copt-level={level}", tools / "test-direct-cmp.rs",
                "-o", binary]).returncode or run([binary]).returncode:
            raise SystemExit("LLVM integer comparison control failed")
        if run([*cmd, f"-Copt-level={level}", tools / "test-direct-fixed.rs",
                "-o", binary]).returncode or run([binary]).returncode:
            raise SystemExit("LLVM fixed-point arithmetic control failed")
        if run([*cmd, f"-Copt-level={level}", tools / "test-direct-frexp.rs",
                "-o", binary]).returncode or run([binary]).returncode:
            raise SystemExit("LLVM frexp control failed")
    print("LLVM integer comparison, fixed-point and frexp controls passed", flush=True)

    failed = False
    try:
        checks = runpy.run_path(str(tools / "test-offload-query.py"))
        checks["check_launch"](offload, run)
        checks["check_mapper_forms"](offload, run)
        print("LLVM OpenMP host launch control passed", flush=True)
    except SystemExit as error:
        print(error, file=sys.stderr)
        failed = True
    retag = run([sys.executable, tools / "test-retag.py", compiler, "--llvm-control"])
    if retag.returncode:
        raise SystemExit("LLVM retag control failed")
    print("LLVM retag control passed", flush=True)
    if failed:
        raise SystemExit(1)
