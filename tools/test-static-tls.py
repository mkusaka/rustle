"""Check imported and locally defined TLS in a static ELF executable without a sysroot."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_ARCH_X86, UC_ARCH_RISCV, UC_MODE_ARM, UC_MODE_64, UC_MODE_RISCV64
from unicorn import UC_ARCH_S390X, UC_MODE_BIG_ENDIAN, s390x_const as z
from unicorn import arm64_const as arm, riscv_const as rv, x86_const as x86

BASE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
"""
SOURCE = BASE + b"""
#[thread_local] #[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
unsafe extern "C" { #[thread_local] static mut FOREIGN: u64; }
#[unsafe(no_mangle)] pub extern "C" fn local() -> *mut u64 { &raw mut SAVED }
#[unsafe(no_mangle)] pub extern "C" fn imported() -> *mut u64 { &raw mut FOREIGN }
"""
PROVIDER = BASE.replace(b"rustle_identity", b"provider_identity") + b"""
#[thread_local] #[unsafe(no_mangle)] pub static mut FOREIGN: u64 = 8;
"""


def run(obj):
    order = ">" if obj[5] == 2 else "<"
    machine, = struct.unpack_from(order + "H", obj, 18)
    if machine == 62:
        cpu = Uc(UC_ARCH_X86, UC_MODE_64)
        result, tp = x86.UC_X86_REG_RAX, x86.UC_X86_REG_FS_BASE
        pc, sp, lr = x86.UC_X86_REG_RIP, x86.UC_X86_REG_RSP, None
        delta = -16
    elif machine == 22:
        cpu = Uc(UC_ARCH_S390X, UC_MODE_BIG_ENDIAN)
        # The ABI splits the thread pointer over AR0 and AR1. These test
        # addresses fit entirely within the low word.
        cpu.reg_write(z.UC_S390X_REG_A0, 0)
        result, tp = z.UC_S390X_REG_R2, z.UC_S390X_REG_A1
        pc, sp, lr = z.UC_S390X_REG_PC, z.UC_S390X_REG_R15, z.UC_S390X_REG_R14
        delta = -16
    elif machine == 183:
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        result, tp = arm.UC_ARM64_REG_X0, arm.UC_ARM64_REG_TPIDR_EL0
        pc, sp, lr = arm.UC_ARM64_REG_PC, arm.UC_ARM64_REG_SP, arm.UC_ARM64_REG_LR
        delta = 16
    else:
        assert machine == 243
        cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
        result, tp = rv.UC_RISCV_REG_A0, rv.UC_RISCV_REG_TP
        pc, sp, lr = rv.UC_RISCV_REG_PC, rv.UC_RISCV_REG_SP, rv.UC_RISCV_REG_RA
        delta = 0
    phoff, shoff = struct.unpack_from(order + "QQ", obj, 32)
    stride, count, size, sections = struct.unpack_from(order + "HHHH", obj, 54)
    cpu.mem_map(0x10000, 0x500000)
    template = None
    for i in range(count):
        tag, _, start, address, _, length = struct.unpack_from(order + "IIQQQQ", obj, phoff + i * stride)
        if tag == 1 and length:
            cpu.mem_write(address, obj[start:start + length])
        if tag == 7:
            template = obj[start:start + length]
    assert template == struct.pack(order + "QQ", 7, 8)
    headers = [struct.unpack_from(order + "IIQQQQIIQQ", obj, shoff + size * i) for i in range(sections)]
    table, = (s for s in headers if s[1] == 2)
    strings = headers[table[6]][4]
    functions = {}
    for at in range(table[4], table[4] + table[5], table[9]):
        name, _, _, _, value, _ = struct.unpack_from(order + "IBBHQQ", obj, at)
        functions[obj[strings + name:].split(b"\0", 1)[0]] = value
    end, stack = 0x60000, 0x70000
    for base in (0x90000, 0xa0000):
        cpu.reg_write(tp, base)
        cpu.mem_write(base + delta, template)
        for func, offset in ((b"local", 0), (b"imported", 8)):
            if lr is None:
                cpu.mem_write(base, struct.pack("<Q", base))
                cpu.mem_write(stack - 8, struct.pack("<Q", end))
            else:
                cpu.reg_write(lr, end)
            cpu.reg_write(sp, stack - 8 if lr is None else stack)
            cpu.emu_start(functions[func], end, count=1000)
            assert cpu.reg_read(pc) == end and cpu.reg_read(result) == base + delta + offset


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    for target in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
                   "riscv64gc-unknown-linux-gnu", "x86_64-unikraft-linux-musl",
                   "s390x-unknown-linux-gnu", "s390x-unknown-linux-musl"):
        args = [] if "unikraft" in target else ["-Crelocation-model=static"]
        with tempfile.TemporaryDirectory() as tmp:
            for name, source in (("client", SOURCE), ("provider", PROVIDER)):
                subprocess.run([compiler, "-Zthreads=1", "-Ccodegen-units=1", "--target", target,
                                "--crate-type=rlib", "-Cpanic=abort", "-Awarnings", "--emit=obj",
                                "-Zcodegen-backend=" + plugin, *args, "-o", name + ".o", "-"],
                               input=source, cwd=tmp, check=True, timeout=90)
            subprocess.run([lld, "-flavor", "gnu", "-static", "--no-relax", "-e", "local",
                            "--image-base=0x100000",
                            "-o", "probe", "client.o", "provider.o"], cwd=tmp, check=True, timeout=60)
            run(Path(tmp, "probe").read_bytes())
            print(f"{target} resolved local and imported variables in two TLS blocks")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
