"""Run statically linked RV64 TLS addresses above a page offset under Unicorn."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV64
from unicorn.riscv_const import UC_RISCV_REG_A0, UC_RISCV_REG_TP, UC_RISCV_REG_RA, UC_RISCV_REG_PC, UC_RISCV_REG_SP

BASE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
"""
# A preceding initialized TLS section forces both HI20 and LO12 to matter.
PADDING = BASE[:BASE.index(b"#[unsafe(no_mangle)]")] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
impl Copy for u64 {}
#[thread_local] #[unsafe(no_mangle)] pub static mut PAD: [u64; 513] = [1; 513];
"""
SOURCE = BASE + b"""
#[thread_local] static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
"""


def run(obj):
    entry, phoff = struct.unpack_from("<QQ", obj, 24)
    stride, count = struct.unpack_from("<HH", obj, 54)
    cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
    cpu.mem_map(0x10000, 0x500000)
    template = None
    for i in range(count):
        kind, _, start, address, _, size, _, _ = struct.unpack_from("<IIQQQQQQ", obj, phoff + i * stride)
        if kind == 1:
            cpu.mem_write(address, obj[start:start+size])
        if kind == 7:
            template = obj[start:start+size]
    assert template == (1).to_bytes(8, "little") * 513 + (7).to_bytes(8, "little")
    end, stack = 0x60000, 0x70000
    for base in (0x90000, 0xa0000):
        cpu.reg_write(UC_RISCV_REG_TP, base)
        cpu.mem_write(base, template)
        cpu.reg_write(UC_RISCV_REG_RA, end)
        cpu.reg_write(UC_RISCV_REG_SP, stack)
        cpu.emu_start(entry, end, count=1000)
        assert cpu.reg_read(UC_RISCV_REG_PC) == end and cpu.reg_read(UC_RISCV_REG_A0) == base + 4104


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"):
        cmd = [compiler, "-Zthreads=1", "-Ccodegen-units=1", "--target", target,
               "--crate-type=rlib", "-Cpanic=abort", "-Awarnings", "--emit=obj",
               "-Zcodegen-backend=" + plugin]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([*cmd, "--crate-name=pad", "-o", "pad.o", "-"],
                           input=PADDING, cwd=tmp, check=True, timeout=90)
            for model in ("initial-exec", "local-exec"):
                subprocess.run([*cmd, "-Ztls-model=" + model, "-o", "p.o", "-"],
                               input=SOURCE, cwd=tmp, check=True, timeout=90)
                subprocess.run([lld, "-flavor", "gnu", "-static", "--no-relax", "-e", "address",
                                "-o", "probe", "pad.o", "p.o"], cwd=tmp, check=True, timeout=60)
                run(Path(tmp, "probe").read_bytes())
                print(f"{target} {model} resolved two TLS blocks")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
