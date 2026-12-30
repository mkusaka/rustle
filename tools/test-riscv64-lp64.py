"""Cross-call integer LP64 functions with no hardware floating point under QEMU."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0]
ARGS = ", ".join(f"x{i}: u64" for i in range(10))
SOURCES = {
    "caller": f"""
unsafe extern "C" {{ fn receive({ARGS}) -> u64; }}
#[unsafe(no_mangle)] pub extern "C" fn send(x: u64) -> u64 {{
    unsafe {{ receive(0, 1, 2, 3, 4, 5, 6, 7, 8, x) }}
}}
""",
    "callee": f"""
#[unsafe(no_mangle)] pub extern "C" fn receive({ARGS}) -> u64 {{ x9 }}
""",
}
# Exercise the first and last argument registers, stack overflow, a branch
# between two IEEE payloads and an indirect call through the integer ABI.
for ty in ("f32", "f64"):
    words = ", ".join(f"x{i}: {ty}" for i in range(10))
    values = ", ".join(["x", *[f"{i}.25" for i in range(1, 9)], "y"])
    SOURCES["caller"] += f"""
unsafe extern "C" {{ fn recv_{ty}({words}, take_first: bool) -> {ty}; }}
#[unsafe(no_mangle)]
pub extern "C" fn send_{ty}(x: {ty}, y: {ty}, first: bool) -> {ty} {{
    unsafe {{ recv_{ty}({values}, first) }}
}}
#[unsafe(no_mangle)]
pub extern "C" fn via_{ty}(f: extern "C" fn({ty}, {ty}, bool) -> {ty}, x: {ty}, y: {ty}) -> {ty} {{
    f(x, y, false)
}}
"""
    SOURCES["callee"] += f"""
#[unsafe(no_mangle)]
pub extern "C" fn recv_{ty}({words}, take_first: bool) -> {ty} {{
    if take_first {{ x0 }} else {{ x9 }}
}}
"""

ENTRY = b"""
.text
.globl _start
_start:
    li a0, 42
    call send
    xori a0, a0, 42
    bnez a0, .Lfail
"""
for ty, width, nan in (("f32", 32, 0xffc01234), ("f64", 64, 0xfff8000000001234)):
    zero = 1 << (width - 1)
    upper = "slli a0, a0, 32" if width == 32 else ""
    ENTRY += f"""
    li a0, {nan}
    li a1, {zero}
    li a2, 1
    call send_{ty}
    {upper}
    li t0, {nan << (64 - width)}
    bne a0, t0, .Lfail
    lla a0, send_{ty}
    li a1, {nan}
    li a2, {zero}
    call via_{ty}
    {upper}
    li t0, {zero << (64 - width)}
    bne a0, t0, .Lfail
""".encode()
ENTRY += b"""
    li a0, 0
    j .Ldone
.Lfail:
    li a0, 1
.Ldone:
    li a7, 93
    ecall
"""


def main(compiler, plugin):
    with tempfile.TemporaryDirectory() as cwd:
        def run(*cmd, **kwargs):
            subprocess.run(cmd, check=True, cwd=cwd, timeout=120, **kwargs)

        run("riscv64-linux-gnu-as", "-march=rv64im", "-mabi=lp64",
            "-o", "entry.o", "-", input=ENTRY)
        for target in ("riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf",
                       "riscv64imac-unknown-nuttx-elf"):
            cpu = "sifive-e51"
            if target.startswith("riscv64im-"):
                cpu += ",c=false,a=false"
            for level in ("0", "3"):
                for role, source in SOURCES.items():
                    for label, backend in (("candidate", plugin), ("control", "llvm")):
                        run(compiler, "-Zcodegen-backend="+backend, "--target="+target,
                            "--crate-name="+role, "--crate-type=lib", "--emit=obj",
                            "-Cpanic=abort", "-Copt-level="+level, "-Aunused-variables",
                            "-o", role+label+".o", "-", input=BASE + source.encode())
                for caller in ("candidate", "control"):
                    for callee in ("candidate", "control"):
                        run("riscv64-linux-gnu-ld", "--no-relax", "-o", "probe", "entry.o",
                            "caller"+caller+".o", "callee"+callee+".o")
                        run("qemu-riscv64", "-cpu", cpu, "./probe")
                        print(target, level, caller, callee, flush=True)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
