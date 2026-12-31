"""Exercise the freestanding mcount ABI, including live FP/GP registers and opt-out."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TARGETS = runpy.run_path(str(HERE / "probe-bare-asm.py"))["TARGETS"]
SOURCE = "#![feature(instrument_fn)]\n" + runpy.run_path(str(HERE / "target-matrix.py"))["SOURCE"].decode()
SOURCE += """
#[unsafe(no_mangle)]
pub extern "C" fn double(x: f64) -> f64 { x }
#[unsafe(no_mangle)]
#[instrument_fn = "off"]
pub extern "C" fn skipped(x: u64) -> u64 { x }
"""
HEAD = """
.data
.p2align 3
count: .quad 0
last_pc: .quad 0
.text
.globl HOOK
HOOK:
"""
ARM = """
    adr x1, count
    ldr x2, [x1]
    add x2, x2, #1
    str x2, [x1]
    str x0, [x1, #8]
    mov x0, #0
    CLOBBER
    ret
.globl _start
_start:
    mov x0, #37
    bl rustle_identity
first:
    cmp x0, #37
    b.ne fail
    adr x1, count
    ldr x2, [x1, #8]
    adr x3, first
    cmp x2, x3
    b.ne fail
    ldr x0, =0xfff8123412345678
    SEND
    bl double
second:
    RECEIVE
    ldr x1, =0xfff8123412345678
    cmp x0, x1
    b.ne fail
    mov x0, #5
    bl skipped
    cmp x0, #5
    b.ne fail
    adr x1, count
    ldp x2, x3, [x1]
    cmp x2, #2
    b.ne fail
    adr x4, second
    cmp x3, x4
    b.ne fail
    mov x0, #0
    b exit
fail:
    mov x0, #1
exit:
    mov x8, #93
    svc #0
"""
RV = """
    la a1, count
    ld a2, 0(a1)
    addi a2, a2, 1
    sd a2, 0(a1)
    sd a0, 8(a1)
    li a0, 0
    CLOBBER
    ret
.globl _start
_start:
    li a0, 37
    call rustle_identity
first:
    li a1, 37
    bne a0, a1, fail
    la a1, last_pc
    ld a2, 0(a1)
    la a3, first
    bne a2, a3, fail
    li a0, 0xfff8123412345678
    SEND
    call double
second:
    RECEIVE
    li a1, 0xfff8123412345678
    bne a0, a1, fail
    li a0, 5
    call skipped
    li a1, 5
    bne a0, a1, fail
    la a1, count
    ld a2, 0(a1)
    li a3, 2
    bne a2, a3, fail
    ld a2, 8(a1)
    la a3, second
    bne a2, a3, fail
    li a0, 0
    j exit
fail:
    li a0, 1
exit:
    li a7, 93
    ecall
"""


def check(compiler, plugin, target):
    arm = target.startswith("aarch64")
    arch = "aarch64" if arm else "riscv64"
    prefix = arch + "-linux-gnu-"
    runner = ["qemu-" + arch]
    asm, send, receive, clobber = [], "", "", ""
    if arm and "softfloat" not in target:
        send, receive, clobber = "fmov d0, x0; mov x0, #0", "fmov x0, d0", "fmov d0, xzr"
    elif target.startswith("riscv64gc"):
        asm = ["-march=rv64gc", "-mabi=lp64d"]
        send, receive, clobber = "fmv.d.x fa0, a0; li a0, 0", "fmv.x.d a0, fa0", "fmv.d.x fa0, zero"
    elif not arm:
        asm = ["-march=rv64im", "-mabi=lp64"]
        runner += ["-cpu", "sifive-e51" + (",a=false,c=false" if target.startswith("riscv64im-") else "")]
    hook = "mcount" if target in TARGETS else "_mcount"
    source = HEAD.replace("HOOK", hook) + (ARM if arm else RV)
    source = source.replace("CLOBBER", clobber).replace("SEND", send).replace("RECEIVE", receive)
    with tempfile.TemporaryDirectory() as work:
        opts = dict(cwd=work, text=True, timeout=90, env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"))
        cmd = [compiler, f"-Zcodegen-backend={plugin}", "--target=" + target, "-Cpanic=abort",
               "--edition=2024", "--crate-type=lib", "--emit=obj", "probe.rs"]
        Path(work, "probe.rs").write_text(SOURCE)
        subprocess.run([prefix + "as", *asm, "-o", "entry.o", "-"], input=source, check=True, **opts)
        subprocess.run([*cmd, "-Zinstrument-mcount=no"], check=True, **opts)
        if "mcount" in subprocess.check_output([prefix + "nm", "-u", "probe.o"], **opts):
            raise SystemExit(f"{target} unexpected profiling hook")
        if plugin != "llvm":
            failed = subprocess.run([*cmd, "-Zinstrument-mcount=fentry"], capture_output=True, **opts)
            if (failed.returncode != 1 or not any(msg in failed.stderr for msg in (
                    "plain fentry on x86-64", "fentry instrumentation is not supported for this target"))):
                raise SystemExit(f"{target} expected fentry diagnostic: {failed.stderr}")
        for opt in (0, 3):
            subprocess.run([*cmd, "-Zinstrument-mcount=yes", f"-Copt-level={opt}"], check=True, **opts)
            subprocess.run([prefix + "ld", "--no-relax", "--gc-sections", "-o", "probe",
                            "entry.o", "probe.o"], check=True, **opts)
            subprocess.run([*runner, "./probe"], check=True, **opts)
            print(f"{target} O{opt} mcount caller PCs, arguments and opt-out passed", flush=True)


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    controls = "--controls" in targets
    if controls:
        targets.remove("--controls")
    for target in targets or TARGETS:
        if controls:
            check(Path(compiler).resolve(strict=True), "llvm", target)
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target)
