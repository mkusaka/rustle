"""Assemble, merge, link and execute no_core bare-metal ARM64 and RV64 objects."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0].decode()
SOURCE = "#![feature(rustc_attrs)]\n" + BASE + """
impl Copy for u64 {}
#[rustc_builtin_macro] macro_rules! global_asm { () => {} }
#[rustc_builtin_macro] macro_rules! asm { () => {} }
#[unsafe(no_mangle)]
pub extern "C" fn bump(mut n: u64) -> u64 {
    unsafe { asm!(OP, n = inout(reg) n, options(nostack, preserves_flags)) }
    n
}
global_asm!(ENTRY);
"""
TARGETS = (
    "aarch64-unknown-none", "aarch64v8r-unknown-none", "aarch64-unknown-nuttx",
    "riscv64gc-unknown-none-elf", "riscv64gc-unknown-nuttx-elf",
    "aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat",
    "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf", "riscv64imac-unknown-nuttx-elf",
)


def check(compiler, plugin, target):
    arm = target.startswith("aarch64")
    if arm:
        prefix, runner = "aarch64-linux-gnu-", ["qemu-aarch64"]
        op = "add {n}, {n}, #4"
        entry = "mov x0, #3; bl bump; sub x0, x0, #7; mov x8, #93; svc #0"
    else:
        cpu = "rv64" if target.startswith("riscv64gc") else "sifive-e51"
        if target.startswith("riscv64im-"):
            cpu += ",a=false,c=false"
        prefix, runner = "riscv64-linux-gnu-", ["qemu-riscv64", "-cpu", cpu]
        op = "addi {n}, {n}, 4"
        entry = "li a0, 3; call bump; addi a0, a0, -7; li a7, 93; ecall"
    source = SOURCE.replace("OP", json.dumps(op)).replace(
        "ENTRY", json.dumps(".text\n.globl _start\n_start:\n" + entry))
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd, **kwargs):
            subprocess.run(cmd, cwd=tmp, check=True, text=True, timeout=90, **kwargs)

        flags = [compiler, "-Zcodegen-backend=" + plugin, "--target=" + target, "--crate-type=lib",
                 "--crate-name=asm_probe", "-Cpanic=abort", "--emit=obj", "-o", "probe.o"]
        if target == "riscv64im-unknown-none-elf":
            # An explicit cross linker takes precedence over default binutils.
            missing = Path(tmp, "missing-gcc")
            result = subprocess.run([*flags, f"-Clinker={missing}", "-"], cwd=tmp,
                                    input=source, text=True, capture_output=True, timeout=90)
            if (result.returncode == 0 or "could not start assembler" not in result.stderr
                    or "missing-as" not in result.stderr or "panicked" in result.stderr):
                raise AssertionError(f"unexpected missing assembler diagnostic: {result.stderr}")
        run(*flags, "-", input=source)
        if not arm:
            flags = int.from_bytes(Path(tmp, "probe.o").read_bytes()[48:52], "little")
            expected = 5 if target.startswith("riscv64gc") else int(target.startswith("riscv64imac"))
            if flags & 7 != expected:
                raise AssertionError(f"incorrect ELF ABI flags {flags:#x} for {target}")
        run(prefix + "ld", "--no-relax", "-o", "probe", "probe.o")
        run(*runner, "./probe")
        print(f"{target} standalone global and inline assembly passed", flush=True)


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for target in TARGETS:
        check(compiler, plugin, target)
