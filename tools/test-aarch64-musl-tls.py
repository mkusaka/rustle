"""Exercise statically linked x86-64 and AArch64 TLS with a synthetic thread pointer."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_ARCH_X86, UC_MODE_ARM, UC_MODE_64
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_TPIDR_EL0
from unicorn.x86_const import UC_X86_REG_RAX, UC_X86_REG_RIP, UC_X86_REG_RSP, UC_X86_REG_FS_BASE

SOURCE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
#[thread_local] static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
"""


def run(obj):
    arm = struct.unpack_from("<H", obj, 18)[0] == 183
    entry, phoff = struct.unpack_from("<QQ", obj, 24)
    stride, count = struct.unpack_from("<HH", obj, 54)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM) if arm else Uc(UC_ARCH_X86, UC_MODE_64)
    pc, sp, result, tp = ((UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_TPIDR_EL0)
                          if arm else (UC_X86_REG_RIP, UC_X86_REG_RSP, UC_X86_REG_RAX, UC_X86_REG_FS_BASE))
    cpu.mem_map(0x10000, 0x500000)
    template = None
    for i in range(count):
        kind, _, start, address, _, size, _, _ = struct.unpack_from("<IIQQQQQQ", obj, phoff + i * stride)
        if kind == 1:
            cpu.mem_write(address, obj[start:start+size])
        if kind == 7:
            template = obj[start:start+size]
    assert template == (7).to_bytes(8, "little")
    end, stack = 0x60000, 0x70000
    for base in (0x90000, 0xa0000):
        address = base + 16 if arm else base - 8
        cpu.reg_write(tp, base)
        cpu.mem_write(address, template)
        if arm:
            cpu.reg_write(UC_ARM64_REG_LR, end)
        else:
            cpu.mem_write(base, base.to_bytes(8, "little"))
            cpu.mem_write(stack - 8, end.to_bytes(8, "little"))
        cpu.reg_write(sp, stack if arm else stack - 8)
        cpu.emu_start(entry, end, count=1000)
        assert cpu.reg_read(pc) == end and cpu.reg_read(result) == address, (hex(cpu.reg_read(result)), hex(address))


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    for target in ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl"):
        for model in ("local-dynamic", "initial-exec", "local-exec"):
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run([compiler, "-Zthreads=1", "-Ccodegen-units=1", "--target", target,
                                "--crate-type=rlib", "-Cpanic=abort", "-Awarnings", "--emit=obj",
                                "-Zcodegen-backend=" + plugin, "-Ztls-model=" + model, "-o", "p.o", "-"],
                               input=SOURCE, cwd=tmp, check=True, timeout=90)
                subprocess.run([lld, "-flavor", "gnu", "-static", "-e", "address", "-o", "probe", "p.o"],
                               cwd=tmp, check=True, timeout=60)
                run(Path(tmp, "probe").read_bytes())
                print(f"{target} {model} resolved two TLS blocks")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
