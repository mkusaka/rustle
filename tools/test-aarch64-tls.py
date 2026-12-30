"""Follow Windows x64 and ARM64 TLS references in linked PE files under Unicorn."""
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_ARCH_X86, UC_MODE_64
from unicorn import x86_const as x86
from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X18, UC_ARM64_REG_SP, UC_ARM64_REG_LR, UC_ARM64_REG_PC

BASE, END, STACK, TEB, SLOTS = 0x10000, 0x70000, 0x80000, 0x90000, 0xa0000
BASE_SOURCE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
"""
# The provider models the loader's assigned module index and a COFF
# section contribution from another object. Its raw symbol avoids
# rustc's Windows-specific shim for exported thread-local definitions.
PROVIDER = BASE_SOURCE.replace(b"rustle_identity", b"provider_identity") + b"""
#[unsafe(no_mangle)] pub static mut _tls_index: u32 = 3;
#[unsafe(no_mangle)] #[unsafe(link_section=".tls$D")] pub static mut FOREIGN: u64 = 11;
"""
SOURCE = BASE_SOURCE + b"""
unsafe extern "C" { #[thread_local] static mut FOREIGN: u64; }
#[unsafe(no_mangle)] pub extern "C" fn addr_d() -> *mut u64 { &raw mut FOREIGN }
#[thread_local] static mut A:u64 = 7;
#[thread_local] #[unsafe(link_section=".tls$B")] static mut B:u64 = 9;
#[thread_local] static mut C:u64 = 0;
#[unsafe(no_mangle)] pub extern "C" fn addr_a() -> *mut u64 { &raw mut A }
#[unsafe(no_mangle)] pub extern "C" fn addr_b() -> *mut u64 { &raw mut B }
#[unsafe(no_mangle)] pub extern "C" fn addr_c() -> *mut u64 { &raw mut C }
"""


def run(dll, symbols):
    pe, = struct.unpack_from("<I", dll, 0x3c)
    count, = struct.unpack_from("<H", dll, pe + 6)
    optional, = struct.unpack_from("<H", dll, pe + 20)
    preferred, = struct.unpack_from("<Q", dll, pe + 24 + 24)
    assert preferred == BASE
    arm = struct.unpack_from("<H", dll, pe + 4)[0] == 0xaa64
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM) if arm else Uc(UC_ARCH_X86, UC_MODE_64)
    teb, sp, result, pc = ((UC_ARM64_REG_X18, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_PC)
                           if arm else (x86.UC_X86_REG_GS_BASE, x86.UC_X86_REG_RSP,
                                        x86.UC_X86_REG_RAX, x86.UC_X86_REG_RIP))
    cpu.mem_map(BASE, 0x100000 - BASE)
    template = b""
    for i in range(count):
        at = pe + 24 + optional + 40 * i
        name, size, rva, raw, offset = struct.unpack_from("<8sIIII", dll, at)
        data = dll[offset:offset + min(raw, size)]
        if data:
            cpu.mem_write(BASE + rva, data)
        if name.rstrip(b"\0") == b".tls":
            flags, = struct.unpack_from("<I", dll, at + 36)
            assert not template and not flags & 0x20000020, "duplicate or executable TLS section"
            template = data
    assert len(template) >= 32
    cpu.mem_write(TEB + 0x58, SLOTS.to_bytes(8, "little"))
    cpu.reg_write(teb, TEB)
    functions = dict(re.findall(r"^ \w+:\w+\s+(addr_[abcd])\s+([0-9a-fA-F]+)\s", symbols, re.M))
    for base in (0xb0000, 0xc0000):
        cpu.mem_write(SLOTS + 3 * 8, base.to_bytes(8, "little"))
        cpu.mem_write(base, template)
        offsets = set()
        for name, initial in (("addr_a", 7), ("addr_b", 9), ("addr_c", 0), ("addr_d", 11)):
            cpu.reg_write(sp, STACK if arm else STACK - 8)
            if arm:
                cpu.reg_write(UC_ARM64_REG_LR, END)
            else:
                cpu.mem_write(STACK - 8, END.to_bytes(8, "little"))
            cpu.emu_start(int(functions[name], 16), END, count=200)
            assert cpu.reg_read(pc) == END
            addr = cpu.reg_read(result)
            assert base <= addr <= base + len(template) - 8
            assert cpu.mem_read(addr, 8) == initial.to_bytes(8, "little")
            assert cpu.reg_read(sp) == STACK
            assert cpu.reg_read(teb) == TEB
            offsets.add(addr - base)
        assert len(offsets) == 4


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    with tempfile.TemporaryDirectory() as tmp:
        for target in ("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm",
                       "x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu",
                       "aarch64-uwp-windows-msvc", "x86_64-win7-windows-gnu"):
            machine = "arm64" if target.startswith("aarch64") else "x64"
            for engine in dict.fromkeys(("llvm", plugin)):
                for name, source in (("index", PROVIDER), ("probe", SOURCE)):
                    subprocess.run([compiler, "--target", target, "-Zcodegen-backend=" + engine,
                                    "-Zthreads=1", "-Ccodegen-units=1", "-Cpanic=abort",
                                    "--crate-type=lib", "-O", "-Awarnings",
                                    "--emit=obj", "-o", name + ".obj", "-"],
                                   input=source, cwd=tmp, check=True, timeout=90)
                subprocess.run([lld, "-flavor", "link", f"-machine:{machine}", "-dll", "-noentry",
                                "-nodefaultlib", "-base:0x10000", "-opt:noref,noicf",
                                "-out:probe.dll", "-map:probe.map", "probe.obj", "index.obj"],
                               cwd=tmp, check=True, timeout=30)
                run(Path(tmp, "probe.dll").read_bytes(), Path(tmp, "probe.map").read_text())
            print(f"{target} resolved four variables in two thread blocks")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
