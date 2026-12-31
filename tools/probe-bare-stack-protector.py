"""Verify compiler stack guard selection with a freestanding test runtime."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("probe-bare-metadata.py")))
# Exercise a large addressable local without requiring core or a C library.
# The callback initially leaves the guard alone. The second call changes
# the test guard, so a protected return must reach __stack_chk_fail.
SOURCE = BASE["SOURCE"].split(b'#[unsafe(no_mangle)] pub extern "C" fn cold_')[0]
DATA = """
.data
.p2align 3
.globl __stack_chk_guard
__stack_chk_guard: .quad 0x12345678
change: .quad 0
.text
.globl _start
_start:
"""
ARM = """
    bl frame
    ldr x1, =change
    mov x2, #1
    str x2, [x1]
    bl frame
    mov x0, #0
    b exit
.globl __stack_chk_fail
__stack_chk_fail:
    mov x0, #41
    ldr x1, =change
    ldr x1, [x1]
    cbnz x1, exit
    mov x0, #42
exit:
    mov x8, #93
    svc #0
.globl sample
sample:
    ldr x1, =__stack_chk_guard
    ldr x2, [x1]
    ldr x3, =change
    ldr x3, [x3]
    add x2, x2, x3
    str x2, [x1]
    mov x0, sp
    ret
"""
RV = """
    call frame
    la t0, change
    li t1, 1
    sd t1, 0(t0)
    call frame
    li a0, 0
    j exit
.globl __stack_chk_fail
__stack_chk_fail:
    li a0, 41
    la t0, change
    ld t0, 0(t0)
    bnez t0, exit
    li a0, 42
exit:
    li a7, 93
    ecall
.globl sample
sample:
    la t0, __stack_chk_guard
    ld t1, 0(t0)
    la t2, change
    ld t2, 0(t2)
    add t1, t1, t2
    sd t1, 0(t0)
    mv a0, sp
    ret
"""


def check(compiler, plugin, target):
    arm = target.startswith("aarch64")
    arch = "aarch64" if arm else "riscv64"
    prefix = arch + "-linux-gnu-"
    asm, runner = [], ["qemu-" + arch]
    if target.startswith("riscv64gc"):
        asm = ["-march=rv64gc", "-mabi=lp64d"]
    elif not arm:
        asm = ["-march=rv64im", "-mabi=lp64"]
        runner += ["-cpu", "sifive-e51" + (",a=false,c=false" if target.startswith("riscv64im-") else "")]
    memset = ".globl memset" + BASE["ARM" if arm else "RV"].split(".globl memset")[1]
    with tempfile.TemporaryDirectory() as work:
        opts = dict(cwd=work, timeout=120, env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"))
        Path(work, "frame.rs").write_bytes(SOURCE)
        subprocess.run([prefix + "as", *asm, "-o", "runtime.o", "-"], check=True, **opts,
                       input=(DATA + (ARM if arm else RV) + memset).encode())
        for level, mode in ((0, "none"), (0, "all"), (3, "all"), (3, "strong")):
            subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target=" + target,
                            "--edition=2024", "-Cpanic=abort", "--crate-type=lib", "--emit=obj",
                            "-Apartial_stack_protector", "-Zallow-partial-mitigations=stack-protector",
                            f"-Copt-level={level}", "-Zstack-protector=" + mode, "frame.rs"],
                           check=True, **opts)
            imports = subprocess.check_output([prefix + "nm", "-u", "frame.o"], **opts).split()
            needed = {b"__stack_chk_guard", b"__stack_chk_fail"}
            if needed.intersection(imports) != (needed if mode != "none" else set()):
                raise SystemExit(f"{target} {mode} unexpected stack guard imports {imports}")
            subprocess.run([prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe",
                            "runtime.o", "frame.o"], check=True, **opts)
            result = subprocess.run([*runner, "./probe"], **opts)
            if result.returncode != (0 if mode == "none" else 41):
                raise SystemExit(f"{target} {mode} unexpected guard test exit {result.returncode}")
            print(f"{target} O{level} stack protection {mode} passed", flush=True)


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    for target in targets or BASE["TARGETS"]:
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target)
