"""Unwind suspended Win64 calls through the linked PE's actual .pdata records."""
import os
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_X86, UC_MODE_64
from unicorn import x86_const as x86

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
BASE, SINK, STACK = 0x10000, 0x20000, 0x3eff8
INT = [getattr(x86, "UC_X86_REG_" + name) for name in
       "RAX RCX RDX RBX RSP RBP RSI RDI R8 R9 R10 R11 R12 R13 R14 R15".split()]
XMM = [getattr(x86, f"UC_X86_REG_XMM{i}") for i in range(16)]
NONVOL = INT[3:4] + INT[5:8] + INT[12:] + XMM[6:]


def fixture():
    src = [SOURCE.decode(), '#[lang = "drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}', "#[unsafe(no_mangle)] pub static mut _fltused: i32 = 0;"]
    for ty in ("u64", "f64"):
        for count in (0, 5, 12, 18):
            signature = ",".join(["u64"] * count)
            args = ",".join(["n"] * count)
            src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn read_{ty}_{count}(
    sink: extern "C" fn({signature}), keep:{ty}, n:u64
) -> {ty} {{ sink({args}); keep }}
""")
    src.append("""
#[repr(C)] pub struct Mixed { pub n0:u64,pub n1:u64,pub n2:u64,pub f0:f64,pub f1:f64 }
#[unsafe(no_mangle)] pub extern "C" fn read_both(
    sink:extern "C" fn(), n0:u64,f0:f64,n1:u64,f1:f64,n2:u64
)->Mixed {
    sink();Mixed{n0,n1,n2,f0,f1}
}
""")
    return "\n".join(src).encode()


def image(data):
    pe, = struct.unpack_from("<I", data, 0x3c)
    count, = struct.unpack_from("<H", data, pe + 6)
    optional, = struct.unpack_from("<H", data, pe + 20)
    out = bytearray(SINK - BASE)
    preferred, = struct.unpack_from("<Q", data, pe + 24 + 24)
    records = []
    for i in range(count):
        at = pe + 24 + optional + 40 * i
        name, size, rva, _, offset = struct.unpack_from("<8sIIII", data, at)
        if rva + size > len(out):
            raise AssertionError("PE probe too large")
        out[rva:rva+size] = data[offset:offset+size]
        if name.rstrip(b"\0") == b".pdata":
            records = list(struct.iter_unpack("<III", out[rva:rva+size]))
    return out, records, preferred


def check(dll, records, rva):
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(BASE, 0x40000 - BASE)
    cpu.mem_write(BASE, bytes(dll))
    cpu.reg_write(x86.UC_X86_REG_RSP, STACK)
    # Mixed returns through a hidden pointer in RCX, moving sink to RDX.
    cpu.reg_write(x86.UC_X86_REG_RCX, SINK)
    cpu.reg_write(x86.UC_X86_REG_RDX, SINK)
    before = {}
    for reg in NONVOL:
        bits = reg | 0x123456789abcd000
        if reg in XMM:
            bits |= 0xabcdef1234567890 << 64
        cpu.reg_write(reg, bits)
        before[reg] = bits
    cpu.emu_start(BASE + rva, SINK, count=256)
    if cpu.reg_read(x86.UC_X86_REG_RIP) != SINK:
        raise AssertionError("probe did not call sink")
    def load(address, size=8):
        return int.from_bytes(cpu.mem_read(address, size), "little")
    sp = cpu.reg_read(x86.UC_X86_REG_RSP)
    pc = load(sp) - BASE
    sp += 8
    [(start, _, meta)] = [r for r in records if r[0] <= pc < r[1]]
    assert start == rva
    version, prolog, nodes, fp = dll[meta:meta+4]
    assert version == 1 and pc >= start + prolog
    restored = {reg: cpu.reg_read(reg) for reg in NONVOL}
    fixed = restored[INT[fp & 15]] - (fp & 0xf0) if fp else sp
    cursor = meta + 4
    end = cursor + nodes * 2
    while cursor < end:
        offset, op = dll[cursor:cursor+2]
        assert offset <= prolog
        cursor += 2
        kind, reg = op & 15, op >> 4
        if kind == 0:
            restored[INT[reg]] = load(sp)
            sp += 8
        elif kind == 1 and reg == 0:
            sp += struct.unpack_from("<H", dll, cursor)[0] * 8
            cursor += 2
        elif kind == 2:
            sp += reg * 8 + 8
        elif kind == 3:
            sp = fixed
        elif kind in (4, 8):
            width, bank = (8, INT) if kind == 4 else (16, XMM)
            slot, = struct.unpack_from("<H", dll, cursor)
            restored[bank[reg]] = load(fixed + slot * width, width)
            cursor += 2
        else:
            raise AssertionError(f"unexpected unwind operation {kind}")
    if cursor != end or sp != STACK or restored != before:
        raise AssertionError("metadata did not recover caller SP and nonvolatile registers")


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    with tempfile.TemporaryDirectory() as tmp:
        for target in ("x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu"):
            for engine in ("llvm", plugin):
                cmd = [compiler, "-Zcodegen-backend=" + engine, "--target", target, "-Cpanic=abort",
                       "-Cforce-unwind-tables", "--crate-type=lib", "-O", "-Awarnings",
                       "--emit=obj", "-o", "probe.obj", "-"]
                subprocess.run(cmd, cwd=tmp, input=fixture(), check=True, timeout=90,
                               env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
                subprocess.run([lld, "-flavor", "link", "-machine:x64", "-dll", "-noentry",
                                "-nodefaultlib", "-opt:noref,noicf", "-out:probe.dll",
                                "-map:probe.map", "probe.obj"], cwd=tmp, check=True, timeout=30)
                dll, records, preferred = image((Path(tmp) / "probe.dll").read_bytes())
                symbols = (Path(tmp) / "probe.map").read_text()
                rvas = re.findall(r"^ \w+:\w+\s+read_\w+\s+([0-9a-fA-F]+)\s", symbols, re.M)
                assert len(rvas) == 9
                for addr in rvas:
                    check(dll, records, int(addr, 16) - preferred)
            print(f"{target} recovered nine interrupted calls and matching controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
