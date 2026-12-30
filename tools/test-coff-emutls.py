"""Check emulated TLS descriptors at the Windows runtime call boundary."""
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_ARCH_X86, UC_MODE_64
from unicorn import x86_const as x86
from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_SP, UC_ARM64_REG_LR, UC_ARM64_REG_PC

BASE, END, STACK = 0x10000, 0x70000, 0x80000
SOURCE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
#[thread_local] static mut A:u64 = 7;
#[thread_local] static mut B:u64 = 9;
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
    sp, result, pc = ((UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_PC)
                      if arm else (x86.UC_X86_REG_RSP, x86.UC_X86_REG_RAX, x86.UC_X86_REG_RIP))
    cpu.mem_map(BASE, 0x100000 - BASE)
    writable = []
    for i in range(count):
        at = pe + 24 + optional + 40 * i
        name, size, rva, raw, offset = struct.unpack_from("<8sIIII", dll, at)
        data = dll[offset:offset + min(raw, size)]
        if data:
            cpu.mem_write(BASE + rva, data)
        assert name.rstrip(b"\0") != b".tls"
        flags, = struct.unpack_from("<I", dll, at + 36)
        if flags & 0x80000000:
            writable.append(range(BASE + rva, BASE + rva + size))
    functions = dict(re.findall(r"^ \w+:\w+\s+(addr_[abc])\s+([0-9a-fA-F]+)\s", symbols, re.M))
    seen = set()
    for name, initial in (("addr_a", 7), ("addr_b", 9), ("addr_c", 0)):
        cpu.reg_write(sp, STACK if arm else STACK - 8)
        if arm:
            cpu.reg_write(UC_ARM64_REG_LR, END)
        else:
            cpu.mem_write(STACK - 8, END.to_bytes(8, "little"))
        cpu.emu_start(int(functions[name], 16), END, count=200)
        assert cpu.reg_read(pc) == END
        addr = cpu.reg_read(result)
        assert any(addr in r and addr + 31 in r for r in writable)
        size, align, key, ptr = struct.unpack("<QQQQ", cpu.mem_read(addr, 32))
        assert (size, align, key) == (8, 8, 0)
        assert (int.from_bytes(cpu.mem_read(ptr, 8), "little") if ptr else 0) == initial
        assert cpu.reg_read(sp) == STACK
        seen.add(addr)
    assert len(seen) == 3


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    with tempfile.TemporaryDirectory() as tmp:
        for target in ("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm",
                       "x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu"):
            machine = "arm64" if target.startswith("aarch64") else "x64"
            # An identity resolver lets us inspect the argument. This checks
            # the ABI, not libgcc's per-thread allocation algorithm.
            provider = SOURCE[:SOURCE.index(b"#[thread_local]")].replace(
                b"rustle_identity", b"provider_identity"
            ) + b"""
#[unsafe(no_mangle)]
pub extern "C" fn __emutls_get_address(descriptor: *mut u64) -> *mut u64 { descriptor }
"""
            for name, source in (("probe", SOURCE), ("resolver", provider)):
                subprocess.run([compiler, "--target", target, "-Zcodegen-backend=" + plugin,
                                "-Ztls-model=emulated", "-Cpanic=abort", "-Zthreads=1", "-Ccodegen-units=1",
                                "--crate-type=lib", "-O", "-Awarnings",
                                "--emit=obj", "-o", name + ".obj", "-"],
                               input=source, cwd=tmp, check=True, timeout=90)
            subprocess.run([lld, "-flavor", "link", f"-machine:{machine}", "-dll", "-noentry",
                            "-nodefaultlib", "-base:0x10000", "-opt:noref,noicf",
                            "-out:probe.dll", "-map:probe.map", "probe.obj", "resolver.obj"],
                           cwd=tmp, check=True, timeout=30)
            run(Path(tmp, "probe.dll").read_bytes(), Path(tmp, "probe.map").read_text())
            print(f"{target} passed writable descriptors, aligned size, and initializer bytes")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
