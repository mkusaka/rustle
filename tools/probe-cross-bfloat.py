"""Check all 65536 bfloat16 encodings on ARM64 soft-float and RV64."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
SOURCE = b"#![feature(cfg_target_has_reliable_f16b)]\n" + BASE + b"""
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);

#[repr(C)]
pub struct Triple(BFloat, BFloat, BFloat);

#[unsafe(no_mangle)]
pub extern "C" fn bf_pack(bits: u16) -> BFloat { BFloat(bits) }
#[unsafe(no_mangle)]
pub extern "C" fn bf_unpack(x: BFloat) -> u16 { x.0 }
// A real codegen invocation must agree with the platform-only query.
#[cfg(any(all(target_arch = "aarch64", target_has_reliable_f16b),
          all(target_arch = "riscv64", not(target_has_reliable_f16b))))]
#[unsafe(no_mangle)]
pub fn bf_rust(x: BFloat) -> BFloat { x }
#[unsafe(no_mangle)]
pub extern "C" fn bf_apply(x: BFloat, f: extern "C" fn(BFloat) -> BFloat) -> BFloat {
    f(x)
}
#[unsafe(no_mangle)]
pub extern "C" fn bf_rotate(v: Triple) -> Triple { Triple(v.1, v.2, v.0) }
#[unsafe(no_mangle)]
pub extern "C" fn bf_ninth(
    _: BFloat, _: BFloat, _: BFloat, _: BFloat,
    _: BFloat, _: BFloat, _: BFloat, _: BFloat, x: BFloat,
) -> BFloat { x }
"""
ARM = """
.text
.globl _start
_start:
    sub sp, sp, #16
    mov x19, #0
    mov x20, #0x10000
    ldr x21, =0xcafe7f80
.Lnext:
    mov x0, x19
    bl bf_pack
    bl bf_rust
    bl bf_unpack
    and x0, x0, #0xffff
    cmp x0, x19
    b.ne .Lfail
    mov x0, x19
    adr x1, .Linvert
    bl bf_apply
    mvn x0, x0
    and x0, x0, #0xffff
    cmp x0, x19
    b.ne .Lfail
    orr x0, x19, x21, lsl #16
    bl bf_rotate
    and x0, x0, #0xffffffffffff
    orr x9, x21, x19, lsl #32
    cmp x0, x9
    b.ne .Lfail
    str x19, [sp]
    mov x0, #7
    bl bf_ninth
    and x0, x0, #0xffff
    cmp x0, x19
    b.ne .Lfail
    add x19, x19, #1
    cmp x19, x20
    b.ne .Lnext
    mov x0, #0
    b .Lexit
.Lfail:
    mov x0, #1
.Lexit:
    mov x8, #93
    svc #0
.Linvert:
    mvn x0, x0
    ret
"""
RV = """
.text
.globl _start
_start:
    addi sp, sp, -16
    li s0, 0
    li s1, 65536
    li s2, 0xcafe7f80
.Lnext:
    mv a0, s0
    call bf_pack
    call bf_rust
    call bf_unpack
    slli a0, a0, 48
    srli a0, a0, 48
    bne a0, s0, .Lfail
    mv a0, s0
    lla a1, .Linvert
    call bf_apply
    not a0, a0
    slli a0, a0, 48
    srli a0, a0, 48
    bne a0, s0, .Lfail
    slli a0, s2, 16
    or a0, a0, s0
    call bf_rotate
    slli a0, a0, 16
    srli a0, a0, 16
    slli t0, s0, 32
    or t0, s2, t0
    bne a0, t0, .Lfail
    sd s0, 0(sp)
    li a0, 7
    call bf_ninth
    slli a0, a0, 48
    srli a0, a0, 48
    bne a0, s0, .Lfail
    addi s0, s0, 1
    bne s0, s1, .Lnext
    li a0, 0
    j .Lexit
.Lfail:
    li a0, 1
.Lexit:
    li a7, 93
    ecall
.Linvert:
    not a0, a0
    ret
"""


LP64D = """
.text
.globl _start
_start:
    li s0, 0
    li s1, 65536
    li s2, 0xcafe7f80
.Lnext:
    # The high 48 bits of a bfloat16 in an LP64D register must be set.
    sub s3, s0, s1
    mv a0, s0
    call bf_pack
    fmv.x.d t0, fa0
    bne t0, s3, .Lfail
    call bf_rust
    fmv.x.d t0, fa0
    bne t0, s3, .Lfail
    call bf_unpack
    bne a0, s0, .Lfail
    fmv.d.x fa0, s3
    lla a0, .Linvert
    call bf_apply
    fmv.x.d t0, fa0
    not t0, t0
    bne t0, s0, .Lfail
    slli a0, s2, 16
    or a0, a0, s0
    call bf_rotate
    slli a0, a0, 16
    srli a0, a0, 16
    slli t0, s0, 32
    or t0, s2, t0
    bne a0, t0, .Lfail
    # Eight named FP arguments occupy fa0..fa7. The ninth uses a0.
    mv a0, s0
    call bf_ninth
    fmv.x.d t0, fa0
    bne t0, s3, .Lfail
    addi s0, s0, 1
    bne s0, s1, .Lnext
    li a0, 0
    j .Lexit
.Lfail:
    li a0, 1
.Lexit:
    li a7, 93
    ecall
.Linvert:
    fmv.x.d t0, fa0
    li t1, 65535
    xor t0, t0, t1
    fmv.d.x fa0, t0
    ret
"""

LP64D_TARGETS = (
    "riscv64-linux-android", "riscv64-oe-linux-gnu", "riscv64-wrs-vxworks",
    "riscv64a23-unknown-linux-gnu", "riscv64gc-unknown-freebsd", "riscv64gc-unknown-fuchsia",
    "riscv64gc-unknown-hermit", "riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl",
    "riscv64gc-unknown-managarm-mlibc", "riscv64gc-unknown-netbsd", "riscv64gc-unknown-none-elf",
    "riscv64gc-unknown-nuttx-elf", "riscv64gc-unknown-openbsd", "riscv64gc-unknown-redox",
)


def check(compiler, plugin, target):
    if target.startswith("aarch64"):
        prefix, asm, flags, runner = "aarch64-linux-gnu-", ARM, [], ["qemu-aarch64"]
    elif target in LP64D_TARGETS:
        prefix, asm = "riscv64-linux-gnu-", LP64D
        if target == "riscv64gc-unknown-fuchsia":
            # Fuchsia reserves gp for its shadow stack. Set aside space
            # above sp and require a balanced shadow stack on return.
            asm = asm.replace("_start:", "_start:\n    addi sp, sp, -128\n    mv gp, sp")
            asm = asm.replace("    li a0, 0", "    bne gp, sp, .Lfail\n    li a0, 0")
        flags, runner = ["-march=rv64gc", "-mabi=lp64d"], ["qemu-riscv64", "-cpu", "max"]
    else:
        cpu = "sifive-e51"
        if target.startswith("riscv64im-"):
            cpu += ",a=false,c=false"
        prefix, asm = "riscv64-linux-gnu-", RV
        flags, runner = ["-march=rv64im", "-mabi=lp64"], ["qemu-riscv64", "-cpu", cpu]
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd, **kwargs):
            subprocess.run(cmd, cwd=tmp, check=True, timeout=90, **kwargs)

        cfg = subprocess.check_output(
            [compiler, "-Zcodegen-backend=" + plugin, "--target=" + target, "--print=cfg"],
            cwd=tmp, timeout=60).splitlines()
        if (b"target_has_reliable_f16b" in cfg) != target.startswith("aarch64"):
            raise AssertionError(f"unexpected reliable bfloat16 cfg for {target}")
        run(prefix + "as", *flags, "-o", "entry.o", "-", input=asm.encode())
        for level in (0, 3):
            run(compiler, "-Zcodegen-backend=" + plugin, "--target=" + target, "--crate-type=lib",
                "--crate-name=bf", "-Cpanic=abort", f"-Copt-level={level}", "--emit=obj",
                "-o", "bf.o", "-", input=SOURCE)
            run(prefix + "ld", "--no-relax", "-o", "probe", "entry.o", "bf.o")
            run(*runner, "./probe")
            print(f"{target} O{level} all bfloat16 payloads passed", flush=True)


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for target in ("aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat",
                   "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf",
                   "riscv64imac-unknown-nuttx-elf", *LP64D_TARGETS):
        check(compiler, plugin, target)
