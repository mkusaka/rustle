"""Link COFF data imports and emulate a Windows loader filling each address cell."""
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_ARCH_X86, UC_MODE_ARM, UC_MODE_64
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0
from unicorn.x86_const import UC_X86_REG_RAX, UC_X86_REG_RIP, UC_X86_REG_RSP

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
"""
PRODUCER = BASE + b"""
#[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
"""
CONSUMER = BASE + b"""
#[link(name="supplier", kind="raw-dylib")]
unsafe extern "C" { static mut SAVED: u64; }
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
"""


def run(image, symbols):
    pe, = struct.unpack_from("<I", image, 0x3c)
    machine, count = struct.unpack_from("<HH", image, pe + 4)
    optional, = struct.unpack_from("<H", image, pe + 20)
    base, = struct.unpack_from("<Q", image, pe + 48)
    length, = struct.unpack_from("<I", image, pe + 80)
    arm = machine == 0xaa64
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM) if arm else Uc(UC_ARCH_X86, UC_MODE_64)
    pc, sp, result = ((UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0) if arm
                      else (UC_X86_REG_RIP, UC_X86_REG_RSP, UC_X86_REG_RAX))
    cpu.mem_map(base, (length + 4095) & -4096)
    cpu.mem_map(0x10000, 0x70000)
    for i in range(count):
        at = pe + 24 + optional + 40 * i
        size, rva, raw, offset = struct.unpack_from("<IIII", image, at + 8)
        if raw:
            cpu.mem_write(base + rva, image[offset:offset + min(raw, size)])
    addresses = dict(re.findall(r"^ \w+:\w+\s+(address|__imp_SAVED)\s+([0-9a-fA-F]+)\s", symbols, re.M))
    end, stack = 0x60000, 0x70000
    for address in (0x20000, 0x30000):
        cpu.mem_write(int(addresses["__imp_SAVED"], 16), address.to_bytes(8, "little"))
        cpu.mem_write(address, (7).to_bytes(8, "little"))
        if arm:
            cpu.reg_write(UC_ARM64_REG_LR, end)
        else:
            cpu.mem_write(stack - 8, end.to_bytes(8, "little"))
        cpu.reg_write(sp, stack if arm else stack - 8)
        cpu.emu_start(int(addresses["address"], 16), end, count=1000)
        assert cpu.reg_read(pc) == end and cpu.reg_read(result) == address


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    for target in ("x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc", "x86_64-pc-windows-gnu"):
        cmd = [compiler, "-Zthreads=1", "-Ccodegen-units=1", "--target", target,
               "--crate-type=rlib", "-Cpanic=abort", "-Awarnings", "--emit=obj"]
        link = [lld, "-flavor", "link", "-dll", "-noentry", "-nodefaultlib"]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([*cmd, "-Zcodegen-backend=llvm", "--crate-name=producer", "-o", "p.obj", "-"],
                           input=PRODUCER, cwd=tmp, check=True, timeout=90)
            subprocess.run([*link, "-export:SAVED,data", "-out:supplier.dll", "-implib:supplier.lib", "p.obj"],
                           cwd=tmp, check=True, timeout=60)
            subprocess.run([*cmd, "-Zcodegen-backend=" + plugin, "--crate-name=consumer", "-o", "c.obj", "-"],
                           input=CONSUMER, cwd=tmp, check=True, timeout=90)
            subprocess.run([*link, "-export:address", "-out:probe.dll", "-map:probe.map", "c.obj", "supplier.lib"],
                           cwd=tmp, check=True, timeout=60)
            run(Path(tmp, "probe.dll").read_bytes(), Path(tmp, "probe.map").read_text())
            print(f"{target} followed two DLL data addresses")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
