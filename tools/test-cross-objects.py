"""Exercise cross-target object emission with the staged compiler alone."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

matrix = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))
compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])


def check(target, expected, *flags):
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--target", target,
           "--crate-name=probe", "--crate-type=lib", "-Cpanic=abort",
           "--emit=obj", "-o", "probe.o", *flags, "-"]
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, input=matrix["SOURCE"], cwd=cwd, capture_output=True,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=60)
        obj = Path(cwd) / "probe.o"
        if isinstance(expected, bytes):
            if result.returncode and expected in result.stderr and not obj.exists():
                return
        elif not result.returncode and obj.is_file() and matrix["signature"](obj.read_bytes()) == expected:
            return
        raise SystemExit(f"Unexpected object or diagnostic for {target} {flags}")


for arch, machine in (("x86_64", 62), ("aarch64", 183), ("riscv64gc", 243)):
    for os_name, abi in (("freebsd", 9), ("hermit", 255), ("openbsd", 12)):
        check(f"{arch}-unknown-{os_name}", ("elf", 2, 1, abi, 0, machine, 5 if machine == 243 else 0))
check("x86_64-unknown-illumos", ("elf", 2, 1, 6, 0, 62, 0))
check("x86_64-pc-solaris", ("elf", 2, 1, 6, 0, 62, 0))
check("x86_64-unknown-uefi", ("coff", "6486"))
check("aarch64-unknown-uefi", ("coff", "64aa"))
check("x86_64-pc-cygwin", ("coff", "6486"))
for features, flags in (("+c", 5), ("-c", 5), ("-c,-zca", 4)):
    check("riscv64gc-unknown-linux-gnu", ("elf", 2, 1, 0, 0, 243, flags),
          "-Ctarget-feature=" + features)
check("riscv64imac-unknown-none-elf", b"LP64D calling convention")
check("aarch64-unknown-linux-gnu_ilp32", b"cannot emit AArch64 ILP32")
check("aarch64_be-unknown-linux-gnu", b"cannot emit big-endian AArch64")
check("aarch64-unknown-none-softfloat", ("elf", 2, 1, 0, 0, 183, 0))
check("x86_64-unknown-trusty", ("elf", 2, 1, 0, 0, 62, 0))
check("riscv64gc-unknown-linux-gnu", b"explicit CPU", "-Ctarget-cpu=native")
check("riscv64gc-unknown-linux-gnu", b"requires target feature d", "-Ctarget-feature=-d")
