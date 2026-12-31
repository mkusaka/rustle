"""Check indirect Rust vector calls and RV64 C vector calls with integer registers."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = b"#![feature(repr_simd, simd_ffi, intrinsics, rustc_attrs, auto_traits)]\n" + runpy.run_path(
    str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0]
TARGETS = ("aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat",
           "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf",
           "riscv64imac-unknown-nuttx-elf")


ADD = b"""
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang="destruct"] pub trait Destruct {}
#[rustc_intrinsic]
#[rustc_nounwind]
pub const unsafe fn simd_add<T>(x: T, y: T) -> T;
"""


def check_vector_ssa(compiler, plugin):
    # Force the x86-64 Linux intrinsic path to produce vector-valued
    # temporaries. Pointer arguments bypass all signature-based checks.
    def target_spec(target):
        return json.loads(subprocess.check_output(
            [compiler, "-Zcodegen-backend=" + plugin, "--target=" + target,
             "-Zunstable-options", "--print=target-spec-json"], timeout=60))

    spec = target_spec("x86_64-unknown-linux-gnu")
    soft = target_spec("x86_64-unknown-none")
    for key in ("rustc-abi", "features"):
        spec[key] = soft[key]
    source = BASE + ADD + b"""
#[repr(simd)] pub struct V([u8; 16]);
impl Copy for u8 {}
impl Copy for V {}
#[unsafe(no_mangle)]
pub unsafe fn vec_add(x: *mut V, y: *mut V) { *x = simd_add(*x, *y); }
"""
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "soft.json").write_text(json.dumps(spec))
        result = subprocess.run(
            [compiler, "-Zcodegen-backend=" + plugin, "-Zunstable-options",
             "--target=soft.json", "--crate-type=lib", "-Cpanic=abort",
             "--emit=obj", "-o", "ssa.o", "-"], input=source,
            capture_output=True, timeout=60, cwd=tmp)
        diagnostic = b"cannot emit floating-point or SIMD values on a soft-float target"
        if (result.returncode != 1 or Path(tmp, "ssa.o").exists()
                or diagnostic not in result.stderr or b"panicked" in result.stderr
                or b"internal compiler error" in result.stderr):
            raise SystemExit(f"expected a vector SSA diagnostic, got {result.stderr!r}")
        print("soft-float vector SSA rejected independently of signatures", flush=True)


def fixture(arm):
    types, caller, callee = "", "", ADD.decode()
    asm = ".text\n.globl _start\n_start:\n"
    for n in (2, 3, 4, 6, 8, 12, 16, 31, 32, 64):
        types += f"#[repr(simd)] pub struct V{n}([u8; {n}]);\n"
        for abi in (("Rust",) if arm else ("Rust", "C")):
            name = f"add_{abi}_{n}"
            args = f"(x: V{n}, y: V{n}) -> V{n}"
            caller += f"""
unsafe extern "{abi}" {{ fn {name}{args}; }}
#[unsafe(no_mangle)]
pub fn call_{name}{args} {{ unsafe {{ {name}(x, y) }} }}
"""
            callee += f"""
#[unsafe(no_mangle)]
pub extern "{abi}" fn {name}{args} {{ unsafe {{ simd_add(x, y) }} }}
"""
            # Rust passes the output pointer in x8 or a0. Keep the inputs
            # aligned, initialize the result to zero and verify all bytes.
            if arm:
                asm += f"""
    adr x0, first
    adr x1, second
    adr x8, result
    mov x9, #{n}
1:  sub x9, x9, #1
    strb wzr, [x8, x9]
    cbnz x9, 1b
    bl call_{name}
    adr x0, result
    adr x1, second
    mov x9, #{n}
2:  sub x9, x9, #1
    ldrb w10, [x0, x9]
    ldrb w11, [x1, x9]
    add w11, w11, #165
    and w11, w11, #255
    cmp w10, w11
    b.ne fail
    cbnz x9, 2b
"""
            else:
                asm += f"""
    lla a0, result
    lla a1, first
    lla a2, second
    li t0, {n}
    mv t1, a0
1:  sb zero, 0(t1)
    addi t0, t0, -1
    addi t1, t1, 1
    bnez t0, 1b
    call call_{name}
    lla a0, result
    lla a1, second
    li t0, {n}
2:  lbu t1, 0(a0)
    lbu t2, 0(a1)
    addi t2, t2, 165
    andi t2, t2, 255
    bne t1, t2, fail
    addi a0, a0, 1
    addi a1, a1, 1
    addi t0, t0, -1
    bnez t0, 2b
"""
    if arm:
        asm += """
    mov x0, #0
    b exit
fail: mov x0, #1
exit: mov x8, #93
    svc #0
.globl memcpy
memcpy:
    mov x3, x0
    cbz x2, 2f
1:  ldrb w4, [x1], #1
    strb w4, [x3], #1
    subs x2, x2, #1
    b.ne 1b
2:  ret
"""
    else:
        asm += """
    li a0, 0
    j exit
fail: li a0, 1
exit: li a7, 93
    ecall
.globl memcpy
memcpy:
    mv t0, a0
    beqz a2, 2f
1:  lbu t1, 0(a1)
    sb t1, 0(t0)
    addi t0, t0, 1
    addi a1, a1, 1
    addi a2, a2, -1
    bnez a2, 1b
2:  ret
"""
    data = ",".join(str((i * 73 + 59) & 255) for i in range(64))
    asm += f"""
.data
.balign 64
first: .fill 64, 1, 0xa5
second: .byte {data}
result: .zero 64
"""
    return asm.encode(), [BASE + (types + part).encode() for part in (caller, callee)]


def check(compiler, plugin, target, controls=False):
    arm = target.startswith("aarch64")
    asm, crates = fixture(arm)
    if arm:
        prefix, flags, runner = "aarch64-linux-gnu-", [], ["qemu-aarch64"]
    else:
        cpu = "sifive-e51"
        if target.startswith("riscv64im-"):
            cpu += ",a=false,c=false"
        prefix = "riscv64-linux-gnu-"
        flags, runner = ["-march=rv64im", "-mabi=lp64"], ["qemu-riscv64", "-cpu", cpu]
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd, **kwargs):
            subprocess.run(cmd, cwd=tmp, check=True, timeout=90, **kwargs)

        run(prefix + "as", *flags, "-o", "entry.o", "-", input=asm)
        backends = [plugin, "llvm"] if controls else [plugin]
        for level in (0, 3):
            for role, source in zip(("caller", "callee"), crates):
                for i, backend in enumerate(backends):
                    run(compiler, "-Zcodegen-backend=" + backend, "--target=" + target,
                        "--crate-name=" + role, "--crate-type=lib", "-Cpanic=abort",
                        f"-Copt-level={level}", "--emit=obj", "-Awarnings",
                        "-o", f"{role}{i}.o", "-", input=source)
            for i in range(len(backends)):
                for j in range(len(backends)):
                    run(prefix + "ld", "--no-relax", "-o", "probe", "entry.o",
                        f"caller{i}.o", f"callee{j}.o")
                    run(*runner, "./probe")
            print(f"{target} O{level} SIMD argument and return tests passed", flush=True)


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:3])
    check_vector_ssa(compiler, plugin)
    for target in TARGETS:
        check(compiler, plugin, target, "--controls" in sys.argv[3:])
