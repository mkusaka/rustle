"""Check scalar population counts without FP/AdvSIMD on soft-float AArch64."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_MODE_BIG_ENDIAN, arm64_const as arm

base = b"#![feature(intrinsics)]\n" + runpy.run_path(
    str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[rustc_intrinsic] pub fn ctpop<T: Copy>(x: T) -> u32;
"""


def functions(obj, be):
    assert obj[:6] == b"\x7fELF\x02" + bytes([2 if be else 1])
    order = ">" if be else "<"
    start, = struct.unpack_from(order + "Q", obj, 40)
    stride, count = struct.unpack_from(order + "HH", obj, 58)
    sections = [struct.unpack_from(order + "IIQQQQIIQQ", obj, start + i * stride) for i in range(count)]
    table, = (s for s in sections if s[1] == 2)
    strings = sections[table[6]][4]
    for pos in range(table[4], table[4] + table[5], table[9]):
        name, info, _, index, offset, length = struct.unpack_from(order + "IBBHQQ", obj, pos)
        if info & 15 != 2 or not index:
            continue
        name = obj[strings + name:].split(b"\0", 1)[0].decode()
        if name.startswith("count"):
            start = sections[index][4] + offset
            yield int(name[5:]), obj[start:start + length]


def execute(width, code, be):
    # Bits 28:25 of A64 encodings are x111 for the SIMD/FP groups.
    # Even a scalar move into a D register may trap with FP access off.
    for word, in struct.iter_unpack("<I", code):
        assert word & 0x0e000000 != 0x0e000000, (width, hex(word))
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN if be else UC_MODE_ARM)
    cpu.mem_map(0x10000, 0x30000)
    cpu.mem_write(0x10000, code)
    for x in (0, 1, (1 << width) - 1, 1 << (width - 1), 0xfedcba98765432100123456789abcdef):
        x &= (1 << width) - 1
        cpu.reg_write(arm.UC_ARM64_REG_SP, 0x40000)
        cpu.reg_write(arm.UC_ARM64_REG_LR, 0x20000)
        # Unused upper bits of narrow register arguments are unspecified.
        cpu.reg_write(arm.UC_ARM64_REG_X0, (x | (-1 << width)) & ((1 << 64) - 1))
        cpu.reg_write(arm.UC_ARM64_REG_X1, x >> 64)
        cpu.emu_start(0x10000, 0x20000, count=500)
        assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x20000
        assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x40000
        assert cpu.reg_read(arm.UC_ARM64_REG_W0) == x.bit_count(), (width, x)


compiler = Path(sys.argv[1]).resolve(strict=True)
flags = ([] if sys.argv[2] == "--llvm-control" else
         ["-Zcodegen-backend=" + str(Path(sys.argv[2]).resolve(strict=True))])
with tempfile.TemporaryDirectory() as d:
    for arch in ("aarch64", "aarch64v8r", "aarch64_be"):
        be = arch == "aarch64_be"
        widths = (8, 16, 32, 64) if be else (8, 16, 32, 64, 128)
        source = base + b"".join(f"""
impl Copy for u{w} {{}}
#[unsafe(no_mangle)] pub extern "C" fn count{w}(x: u{w}) -> u32 {{ ctpop(x) }}
""".encode() for w in widths)
        for level in (0, 3):
            subprocess.run([compiler, *flags, "--target", arch + "-unknown-none-softfloat",
                            "-Cpanic=abort", f"-Copt-level={level}", "--emit=obj", "--crate-type=lib",
                            "-o", "check.o", "-"], env=dict(os.environ, RUSTC_BOOTSTRAP="1"),
                           input=source, cwd=d, check=True, timeout=60)
            code = dict(functions((Path(d) / "check.o").read_bytes(), be))
            assert set(code) == set(widths)
            for width in widths:
                execute(width, code[width], be)
            print(arch, level, "ok")
