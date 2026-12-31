"""Verify C and Rust sibling tail calls with independent assembly callees."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TARGETS = runpy.run_path(str(HERE / "probe-bare-asm.py"))["TARGETS"]
SOURCE = "#![feature(explicit_tail_calls)]\n#![allow(incomplete_features)]\n"
SOURCE += runpy.run_path(str(HERE / "target-matrix.py"))["SOURCE"].split(b"#[unsafe")[0].decode()
SOURCE += """
#[lang = "drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
impl Copy for u64 {}
unsafe extern "C" {
    fn swap_target(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64,
                   h: u64, i: u64, j: u64) -> u64;
    fn pair_target(a: u64, b: u64) -> u64;
    fn double_target(a: f64, b: f64) -> f64;
}
unsafe extern "Rust" { fn rust_target(a: u64, b: u64) -> u64; }
#[unsafe(no_mangle)]
pub unsafe extern "C" fn swap(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64,
                              h: u64, i: u64, j: u64) -> u64 {
    unsafe { become swap_target(j, i, h, g, f, e, d, c, b, a) }
}
#[unsafe(no_mangle)]
pub static mut INDIRECT: unsafe extern "C" fn(u64, u64) -> u64 = pair_target;
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pair(a: u64, b: u64) -> u64 {
    unsafe { become INDIRECT(b, a) }
}
#[unsafe(no_mangle)]
pub unsafe fn rust_pair(a: u64, b: u64) -> u64 {
    unsafe { become rust_target(b, a) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn double(a: f64, b: f64) -> f64 {
    unsafe { become double_target(b, a) }
}
"""

# The assembly caller reserves exactly two overflow slots. A sibling
# transfer must restore its original SP before entering each callee.
ARM = """
.text
.globl _start
_start:
    sub sp, sp, #16
    mov x19, sp
    ldr x20, =400000
    adr x21, after
    b init
.globl swap_target
swap_target:
    cmp sp, x19
    b.ne fail
    cmp x30, x21
    b.ne fail
    ldp x8, x9, [sp]
    CHECK
    subs x20, x20, #1
    b.eq after
init:
    INIT
    stp x8, x9, [sp]
    mov x30, x21
    b swap
after:
    mov x0, #4
    mov x1, #5
    bl pair
    mov x0, #4
    mov x1, #5
    bl rust_pair
    mov x0, #0
    ldr x1, =0xfff8123412345678
    SEND
    bl double
    RECEIVE
    ldr x1, =0xfff8123412345678
    cmp x0, x1
    b.ne fail
    mov x0, #0
    b exit
.globl pair_target, rust_target
pair_target:
rust_target:
    cmp x0, #5
    b.ne fail
    cmp x1, #4
    b.ne fail
.globl double_target
double_target:
    cmp sp, x19
    b.ne fail
    ret
fail:
    mov x0, #1
exit:
    mov x8, #93
    svc #0
"""
RV = """
.text
.globl _start
_start:
    addi sp, sp, -16
    mv s1, sp
    li s2, 400000
    la s3, after
    j init
.globl swap_target
swap_target:
    bne sp, s1, fail
    bne ra, s3, fail
    ld t0, 0(sp)
    ld t1, 8(sp)
    CHECK
    addi s2, s2, -1
    beqz s2, after
init:
    INIT
    sd t0, 0(sp)
    sd t1, 8(sp)
    mv ra, s3
    tail swap
after:
    li a0, 4
    li a1, 5
    call pair
    li a0, 4
    li a1, 5
    call rust_pair
    li a0, 0
    li a1, 0xfff8123412345678
    SEND
    call double
    RECEIVE
    li a1, 0xfff8123412345678
    bne a0, a1, fail
    li a0, 0
    j exit
.globl pair_target, rust_target
pair_target:
rust_target:
    li t0, 5
    bne a0, t0, fail
    li t0, 4
    bne a1, t0, fail
.globl double_target
double_target:
    bne sp, s1, fail
    ret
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
    args, send, receive = [], "", ""
    if arm:
        init = "; ".join(f"mov x{i}, #{i+1}" for i in range(10))
        checks = "; ".join(f"cmp x{i}, #{10-i}; b.ne fail" for i in range(10))
        if "softfloat" not in target:
            send, receive = "fmov d0, x0; fmov d1, x1; mov x1, #0", "fmov x0, d0"
    else:
        regs = [f"a{i}" for i in range(8)] + ["t0", "t1"]
        init = "; ".join(f"li {reg}, {i+1}" for i, reg in enumerate(regs))
        checks = "; ".join(f"li t2, {10-i}; bne {reg}, t2, fail" for i, reg in enumerate(regs))
        if target.startswith("riscv64gc"):
            args = ["-march=rv64gc", "-mabi=lp64d"]
            send, receive = "fmv.d.x fa0, a0; fmv.d.x fa1, a1; li a1, 0", "fmv.x.d a0, fa0"
        else:
            args = ["-march=rv64im", "-mabi=lp64"]
            runner += ["-cpu", "sifive-e51" + (",a=false,c=false" if target.startswith("riscv64im-") else "")]
    entry = (ARM if arm else RV).replace("INIT", init).replace("CHECK", checks)
    entry = entry.replace("SEND", send).replace("RECEIVE", receive)
    entry += """
.data
.p2align 3
.globl __stack_chk_guard
__stack_chk_guard: .quad 0x12345678
.text
.globl __stack_chk_fail
.set __stack_chk_fail, fail
"""
    with tempfile.TemporaryDirectory() as work:
        def run(*cmd, source=None):
            subprocess.run(cmd, cwd=work, input=source, text=True, check=True, timeout=120,
                           env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"))

        run(prefix + "as", *args, "-o", "entry.o", "-", source=entry)
        Path(work, "tail.rs").write_text(SOURCE)
        for opt in (0, 3):
            guards = (["-Zstack-protector=all", "-Apartial_stack_protector",
                       "-Zallow-partial-mitigations=stack-protector"] if opt == 3 else [])
            run(compiler, f"-Zcodegen-backend={plugin}", "--target=" + target, "--edition=2024",
                "--crate-type=lib", "--emit=obj", "-Cpanic=abort", f"-Copt-level={opt}", *guards, "tail.rs")
            imports = subprocess.check_output([prefix + "nm", "-u", "tail.o"], cwd=work, timeout=90).split()
            for name in (b"__stack_chk_guard", b"__stack_chk_fail"):
                if (name in imports) != bool(guards):
                    raise SystemExit(f"{target} O{opt} wrong imports {imports}")
            run(prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe", "entry.o", "tail.o")
            run(*runner, "./probe")
            print(f"{target} O{opt} sibling calls and 400000 ten-argument transfers passed", flush=True)


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    for target in targets or TARGETS:
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target)
