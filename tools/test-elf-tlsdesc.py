"""Link ELF shared objects and check the TLS descriptor calling convention under Unicorn."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_ARCH_X86, UC_ARCH_RISCV, UC_MODE_ARM, UC_MODE_64, UC_MODE_RISCV64
from unicorn import arm64_const as arm, riscv_const as rv, x86_const as x86

SOURCE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
#[thread_local] #[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
"""
IMAGE, END, STACK, RESOLVER = 0x100000, 0x60000, 0x70000, 0x80000


def run(obj):
    machine, = struct.unpack_from("<H", obj, 18)
    # Each resolver returns the second descriptor word (TP-relative
    # offset). RV64 returns via t0, whereas AArch64 uses the ordinary LR.
    if machine == 62:
        cpu = Uc(UC_ARCH_X86, UC_MODE_64)
        kind, code = 36, bytes.fromhex("48 8b 40 08 c3")
        result, tp = x86.UC_X86_REG_RAX, x86.UC_X86_REG_FS_BASE
        pc, sp, lr = x86.UC_X86_REG_RIP, x86.UC_X86_REG_RSP, None
    elif machine == 183:
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        kind, code = 1031, struct.pack("<II", 0xf9400400, 0xd65f03c0)
        result, tp = arm.UC_ARM64_REG_X0, arm.UC_ARM64_REG_TPIDR_EL0
        pc, sp, lr = arm.UC_ARM64_REG_PC, arm.UC_ARM64_REG_SP, arm.UC_ARM64_REG_LR
    else:
        assert machine == 243
        cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
        kind, code = 12, struct.pack("<II", 0x00853503, 0x00028067)
        result, tp = rv.UC_RISCV_REG_A0, rv.UC_RISCV_REG_TP
        pc, sp, lr = rv.UC_RISCV_REG_PC, rv.UC_RISCV_REG_SP, rv.UC_RISCV_REG_RA
    entry, phoff, shoff = struct.unpack_from("<QQQ", obj, 24)
    stride, count, size, sections = struct.unpack_from("<HHHH", obj, 54)
    cpu.mem_map(0x10000, 0x500000)
    # Fuchsia reserves a separate shadow call stack on ARM64 and RV64.
    if machine == 183:
        cpu.reg_write(arm.UC_ARM64_REG_X18, 0x50000)
    elif machine == 243:
        cpu.reg_write(rv.UC_RISCV_REG_GP, 0x50000)
    for i in range(count):
        tag, _, start, address, _, length = struct.unpack_from("<IIQQQQ", obj, phoff + i * stride)
        if tag == 1 and length:
            cpu.mem_write(IMAGE + address, obj[start:start + length])
    headers = [struct.unpack_from("<IIQQQQIIQQ", obj, shoff + size * i) for i in range(sections)]
    descriptor, = (struct.unpack_from("<Q", obj, at)[0]
                   for s in headers if s[1] == 4
                   for at in range(s[4], s[4] + s[5], s[9])
                   if struct.unpack_from("<I", obj, at + 8)[0] == kind)
    cpu.mem_write(RESOLVER, code)
    for base, offset in ((0x90000, 0x1230), (0xa0000, -0x128)):
        cpu.reg_write(tp, base)
        cpu.mem_write(IMAGE + descriptor, struct.pack("<Qq", RESOLVER, offset))
        if lr is None:
            cpu.mem_write(base, struct.pack("<Q", base))
            cpu.mem_write(STACK - 8, struct.pack("<Q", END))
        else:
            cpu.reg_write(lr, END)
        cpu.reg_write(sp, STACK - 8 if lr is None else STACK)
        cpu.emu_start(IMAGE + entry, END, count=1000)
        assert cpu.reg_read(pc) == END and cpu.reg_read(result) == base + offset


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    for target in ("x86_64-unknown-fuchsia", "aarch64-unknown-fuchsia",
                   "riscv64gc-unknown-fuchsia", "riscv64-linux-android"):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([compiler, "-Zthreads=1", "-Ccodegen-units=1", "--target", target,
                            "--crate-type=rlib", "-Cpanic=abort", "-Awarnings", "--emit=obj",
                            "-Zcodegen-backend=" + plugin, "-Ztls-model=global-dynamic", "-o", "p.o", "-"],
                           input=SOURCE, cwd=tmp, check=True, timeout=90)
            subprocess.run([lld, "-flavor", "gnu", "-shared", "-z", "defs", "-e", "address",
                            "-o", "probe.so", "p.o"], cwd=tmp, check=True, timeout=60)
            run(Path(tmp, "probe.so").read_bytes())
            print(f"{target} resolved two signed TLS descriptor offsets")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
