"""Exercise Fuchsia global assembly selection and standalone ELF merging."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


SOURCE = runpy.run_path(str(Path(__file__).with_name("probe-bare-asm.py")))["SOURCE"]
ENTRY = """
.text
.globl _start
_start:
    sub sp, sp, #4096
    mov x18, sp
    mov x0, #3
    bl bump
    sub x0, x0, #7
    cmp sp, x18
    b.eq 1f
    mov x0, #1
1:  mov x8, #93
    svc #0
"""
SOURCE = SOURCE.replace("OP", json.dumps("add {n}, {n}, #4")).replace("ENTRY", json.dumps(ENTRY))


def main(compiler, plugin, tmp):
    flags = [compiler, f"-Zcodegen-backend={plugin}", "--target=aarch64-unknown-fuchsia",
             "--crate-type=lib", "--crate-name=fuchsia_asm", "-Cpanic=abort"]
    opts = dict(cwd=tmp, timeout=90, text=True)
    missing = tmp / "missing-ld.bfd"
    result = subprocess.run([*flags, f"-Clinker={missing}", "--emit=obj", "-"], input=SOURCE,
                            capture_output=True, **opts)
    assert result.returncode and str(tmp / "missing-as") + ":" in result.stderr, result.stderr
    for mode, linker in (("default", []), ("driver", ["-Clinker=aarch64-linux-gnu-gcc"]),
                         ("bfd", ["-Clinker=aarch64-linux-gnu-ld.bfd"])):
        for kind, suffix in (("obj", "o"), ("link", "rlib")):
            obj = f"{mode}.{suffix}"
            subprocess.run([*flags, *linker, f"--emit={kind}", "-o", obj, "-"], input=SOURCE,
                           check=True, **opts)
            subprocess.run(["aarch64-linux-gnu-ld.bfd", "-static", "--no-relax", "-e", "_start",
                            "-u", "_start", obj, "-o", "probe"], check=True, **opts)
            subprocess.run(["qemu-aarch64", "./probe"], check=True, **opts)
            print(mode, kind, "inline and global assembly passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(*(Path(x).resolve(strict=True) for x in sys.argv[1:]), Path(tmp))
