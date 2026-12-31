"""Assemble, merge, link and execute no_core bare-metal ARM64 and RV64 objects."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0].decode()
SOURCE = "#![feature(rustc_attrs)]\n" + BASE + """
impl Copy for u64 {}
#[lang = "drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
#[rustc_builtin_macro] macro_rules! global_asm { () => {} }
#[rustc_builtin_macro] macro_rules! asm { () => {} }
#[unsafe(no_mangle)]
pub extern "C" fn bump(mut n: u64) -> u64 {
    unsafe { asm!(OP, n = inout(reg) n, options(nostack, preserves_flags)) }
    n
}
#[unsafe(no_mangle)]
pub extern "C" fn cold(n: u64) -> u64 { n }
#[unsafe(no_mangle)]
pub static mut LIVE: u64 = 3;
#[unsafe(no_mangle)]
pub static mut DEAD: u64 = 99;
global_asm!(ENTRY);
"""
TARGETS = (
    "aarch64-unknown-none", "aarch64v8r-unknown-none", "aarch64-unknown-nuttx",
    "riscv64gc-unknown-none-elf", "riscv64gc-unknown-nuttx-elf",
    "aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat",
    "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf", "riscv64imac-unknown-nuttx-elf",
)


def check(compiler, plugin, target, wrapper=None, env=None):
    arm = target.startswith("aarch64")
    if arm:
        prefix, runner = "aarch64-linux-gnu-", ["qemu-aarch64"]
        op = "add {n}, {n}, #4"
        entry = "ldr x0, =LIVE; ldr x0, [x0]; bl bump; sub x0, x0, #7; mov x8, #93; svc #0"
    else:
        cpu = "rv64" if target.startswith("riscv64gc") else "sifive-e51"
        if target.startswith("riscv64im-"):
            cpu += ",a=false,c=false"
        prefix, runner = "riscv64-linux-gnu-", ["qemu-riscv64", "-cpu", cpu]
        op = "addi {n}, {n}, 4"
        entry = (".option push; .option norelax; la a0, LIVE; ld a0, 0(a0); .option pop; "
                 "call bump; addi a0, a0, -7; li a7, 93; ecall")
    source = SOURCE.replace("OP", json.dumps(op)).replace(
        "ENTRY", json.dumps(".text\n.globl _start\n_start:\n" + entry))
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd, **kwargs):
            subprocess.run(cmd, cwd=tmp, check=True, text=True, timeout=90, **kwargs)

        if wrapper:
            # Requiring inline and global assembly exercises as and the
            # intermediate ld.bfd -r, followed by a final direct ld.bfd.
            command = [wrapper, compiler, "--target=" + target, "--crate-type=bin",
                       "--crate-name=asm_probe", "-Cpanic=abort", "-o", "probe", "-"]
            run(*command, input="#![no_main]\n" + source, env=env)
            data = Path(tmp, "probe").read_bytes()
            if (data[:6] != b"\x7fELF\x02\x01" or data[18] != (183 if arm else 243)
                    or b".interp\x00" in data or b".dynamic\x00" in data):
                raise AssertionError(f"{target} expected a static freestanding ELF executable")
            run(*runner, "./probe")
            print(f"{target} freestanding compiler wrapper execution passed", flush=True)
            return

        flags = [compiler, "-Zcodegen-backend=" + plugin, "--target=" + target, "--crate-type=lib",
                 "--crate-name=asm_probe", "-Cpanic=abort", "-Zfunction-sections=yes", "--emit=obj=probe.o,asm=probe.s"]
        if target == "riscv64im-unknown-none-elf":
            # An explicit cross linker takes precedence over default binutils.
            missing = Path(tmp, "missing-gcc")
            result = subprocess.run([*flags, f"-Clinker={missing}", "-"], cwd=tmp,
                                    input=source, text=True, capture_output=True, timeout=90)
            if (result.returncode == 0 or "could not start assembler" not in result.stderr
                    or "missing-as" not in result.stderr or "panicked" in result.stderr):
                raise AssertionError(f"unexpected missing assembler diagnostic: {result.stderr}")
        run(*flags, "-", input=source)
        arch = target.split("-", 1)[0]
        asm = [] if arm else ["-march=" + arch.replace("riscv64", "rv64"),
                              "-mabi=lp64d" if arch == "riscv64gc" else "-mabi=lp64"]
        run(prefix + "as", *asm, "-o", "roundtrip.o", "probe.s")
        for obj in ("probe.o", "roundtrip.o"):
            if not arm:
                flags = int.from_bytes(Path(tmp, obj).read_bytes()[48:52], "little")
                expected = 5 if target.startswith("riscv64gc") else int(target.startswith("riscv64imac"))
                if flags & 7 != expected:
                    raise AssertionError(f"incorrect ELF ABI flags {flags:#x} for {target} {obj}")
            run(prefix + "ld", "--no-relax", "--gc-sections", "-o", "probe", obj)
            run(*runner, "./probe")
            names = subprocess.check_output([prefix + "nm", "probe"], cwd=tmp, timeout=90).split()
            if b"cold" in names or b"DEAD" in names or not {b"bump", b"LIVE"}.issubset(names):
                raise AssertionError(f"{target} {obj} incorrect section GC {names}")
        print(f"{target} object and reassembled code passed execution and section GC", flush=True)


if __name__ == "__main__":
    compiler, plugin, *wrappers = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    if wrappers:
        env = dict(os.environ, RUSTLE_CLIF_ONLY="1", RUSTLE_ENGINE="cranelift",
                   RUSTLE_CLIF_BACKEND=plugin, RUSTLE_BACKEND=plugin,
                   RUSTLE_WRAPPING="1", RUSTLE_MODE="oneshot")
        env["RUSTLE_CLIF_VERSION"] = subprocess.check_output(
            [compiler, "-Zcodegen-backend=" + plugin, "-vV"], env=env, text=True, timeout=90)
        for wrapper in wrappers:
            for target in TARGETS:
                check(compiler, plugin, target, wrapper, env)
    else:
        for target in TARGETS:
            check(compiler, plugin, target)
