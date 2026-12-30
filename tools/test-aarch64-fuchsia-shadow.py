"""Check nested Fuchsia shadow stacks with a freestanding QEMU Linux harness."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0]
# A Linux exit syscall is the only OS interface. No Fuchsia runtime is linked.
ENTRY = {
    "aarch64": """
_start:
    adr x18, shadow
    mov x0, #42
    bl outer
resume:
    cmp x0, #42
    b.ne fail
    adr x1, shadow
    cmp x18, x1
    b.ne fail
    mov x0, #0
    b exit
checkpoint:
    adr x1, shadow
    add x2, x1, #16
    cmp x18, x2
    b.ne fail
    ldp x3, x4, [x1]
    adr x5, resume
    cmp x3, x5
    b.ne fail
    cbz x4, fail
    cmp x3, x4
    b.eq fail
    ret
fail:
    mov x0, #1
exit:
    mov x8, #93
    svc #0
""",
    "riscv64": """
.option norelax
_start:
    lla gp, shadow
    li a0, 42
    call outer
resume:
    li t1, 42
    bne a0, t1, fail
    lla t1, shadow
    bne gp, t1, fail
    li a0, 0
    j exit
checkpoint:
    lla t1, shadow
    addi t2, t1, 16
    bne gp, t2, fail
    ld t3, 0(t1)
    ld t4, 8(t1)
    lla t5, resume
    bne t3, t5, fail
    beqz t4, fail
    beq t3, t4, fail
    ret
fail:
    li a0, 1
exit:
    li a7, 93
    ecall
""",
}


def source(name, callee):
    return BASE + f"""
impl Copy for u64 {{}}
unsafe extern "C" {{ fn {callee}(x:u64) -> u64; }}
#[unsafe(no_mangle)] pub extern "C" fn {name}(x:u64) -> u64 {{
    unsafe {{ {callee}(x); }}
    x
}}
""".encode()


def main(compiler, plugin):
    with tempfile.TemporaryDirectory() as cwd:
        def run(*cmd, **kwargs):
            return subprocess.run(cmd, check=True, cwd=cwd, timeout=120, **kwargs)

        for arch, code in ENTRY.items():
            target = ("riscv64gc" if arch == "riscv64" else arch) + "-unknown-fuchsia"
            prefix = arch + "-linux-gnu-"
            asm = ".text\n.globl _start, checkpoint\n" + code + "\n.bss\n.balign 16\nshadow: .space 256\n"
            run(prefix+"as", "-o", "entry.o", "-", input=asm.encode())
            for level in ("0", "3"):
                for name, callee in (("outer", "inner"), ("inner", "checkpoint")):
                    for label, engine in (("candidate", plugin), ("control", "llvm")):
                        run(compiler, "-Zcodegen-backend="+engine, "--target="+target,
                            "--crate-name="+name, "--crate-type=lib", "--emit=obj",
                            "-Cpanic=abort", "-Copt-level="+level, "-o", name+label+".o",
                            "-", input=source(name, callee))
                for outer in ("candidate", "control"):
                    for inner in ("candidate", "control"):
                        run(prefix+"ld", "--no-relax", "-o", "probe", "entry.o",
                            "outer"+outer+".o", "inner"+inner+".o")
                        run("qemu-"+arch, "./probe")
                        print(target, level, outer, inner, flush=True)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
