"""Check all raw bfloat16 encodings across big-endian scalar boundaries."""
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN
from unicorn import arm64_const as arm

SOURCE = b"#![feature(intrinsics, cfg_target_has_reliable_f16b)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);

#[rustc_intrinsic]
unsafe fn unchecked_shl<T, U>(x: T, y: U) -> T;
#[rustc_intrinsic]
unsafe fn transmute<T, U>(x: T) -> U;

#[allow(unnecessary_transmutes)]
#[cfg(target_has_reliable_f16b)]
// Same bit extension used by core::num::f16b's From impl.
#[unsafe(no_mangle)]
pub extern "C" fn widen(x: BFloat) -> f32 {
    unsafe { transmute(unchecked_shl(x.0 as u32, 16u32)) }
}


#[unsafe(no_mangle)]
pub extern "C" fn pack(x: u16) -> BFloat { BFloat(x) }
#[unsafe(no_mangle)]
pub extern "C" fn unpack(x: BFloat) -> u16 { x.0 }
#[unsafe(no_mangle)]
pub fn identity(x: BFloat) -> BFloat { x }
#[unsafe(no_mangle)]
pub extern "C" fn apply(x: BFloat, f: extern "C" fn(BFloat) -> BFloat) -> BFloat { f(x) }
#[unsafe(no_mangle)]
pub extern "C" fn ninth(
    _: BFloat, _: BFloat, _: BFloat, _: BFloat,
    _: BFloat, _: BFloat, _: BFloat, _: BFloat, x: BFloat,
) -> BFloat { x }
"""
START = """
.text
.globl _start
_start:
    mov x21, x30
    sub sp, sp, #16
    mov x19, #0
    mov x20, #0x10000
.Lnext:
    mov x0, x19
    bl pack
    umov w9, v0.h[0]
    cmp w9, w19
    b.ne .Lfail
    bl identity
    bl unpack
    uxth w0, w0
    cmp w0, w19
    b.ne .Lfail
    mov v0.h[0], w19
    bl widen
    fmov w9, s0
    cmp w9, w19, lsl #16
    b.ne .Lfail
    mov v0.h[0], w19
    adr x0, .Linvert
    bl apply
    umov w9, v0.h[0]
    eor w9, w9, #0xffff
    cmp w9, w19
    b.ne .Lfail
    // AAPCS64 BE right-justifies the ninth narrow scalar in its slot.
    str x19, [sp]
    movi v0.16b, #7
    bl ninth
    umov w9, v0.h[0]
    cmp w9, w19
    b.ne .Lfail
    add x19, x19, #1
    cmp x19, x20
    b.ne .Lnext
.Lfail:
    add sp, sp, #16
    ret x21
.Linvert:
    not v0.8b, v0.8b
    ret
"""


# BE8 soft-float carries the same raw bits in w0. The callback
# address follows the payload in x1. No FP instruction may execute.
SOFT = START.replace("umov w9, v0.h[0]", "uxth w9, w0").replace(
    "mov v0.h[0], w19", "mov w0, w19").replace(
    "fmov w9, s0", "mov w9, w0").replace(
    "adr x0, .Linvert", "adr x1, .Linvert").replace(
    "movi v0.16b, #7", "mov w0, #7").replace("not v0.8b, v0.8b", "mvn w0, w0")


def uses_fp(obj):
    # Some Unicorn models execute fmov even with CPACR_EL1 cleared.
    # Check the actual object, including any register allocator spills.
    code = subprocess.check_output(["aarch64-linux-gnu-objdump", "-d", "--no-show-raw-insn", obj],
                                   text=True, timeout=30)
    instructions = re.findall(r"^\s*[0-9a-f]+:\s+(.+)$", code, re.M)
    assert instructions, code
    for insn in instructions:
        if re.search(r"\b(?:[bhsdqvz]\d{1,2}|fpcr|fpsr)\b", insn):
            return True
    return False


def run(image):
    assert image[:6] == b"\x7fELF\x02\x02"
    entry, phoff = struct.unpack_from(">QQ", image, 24)
    stride, count = struct.unpack_from(">HH", image, 54)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN)
    cpu.mem_map(0x10000, 0x500000)
    for i in range(count):
        tag, _, start, address, _, length = struct.unpack_from(">IIQQQQ", image, phoff + i * stride)
        if tag == 1 and length:
            cpu.mem_write(address, image[start:start + length])
    cpu.reg_write(arm.UC_ARM64_REG_SP, 0x80000)
    cpu.reg_write(arm.UC_ARM64_REG_LR, 0x60000)
    cpu.emu_start(entry, 0x60000, count=16000000)
    assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x60000
    assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x80000
    result = cpu.reg_read(arm.UC_ARM64_REG_X19)
    assert result == 65536, f"failed at {result:#06x}"


def check(compiler, plugin, tmp):
    for name in ("linux-gnu", "linux-musl", "netbsd", "hermit", "none-softfloat"):
        soft = name == "none-softfloat"
        subprocess.run(["aarch64-linux-gnu-as", "-EB", "-o", "start.o", "-"],
                       cwd=tmp, check=True, input=(SOFT if soft else START).encode())
        target = "aarch64_be-unknown-" + name
        cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}",
                                       "--target", target, "--print=cfg"], text=True)
        assert "target_has_reliable_f16b" in cfg.splitlines()
        for level in (0, 3):
            subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target", target,
                            "-Cpanic=abort", "--emit=obj", f"-Copt-level={level}",
                            "--crate-type=lib", "--crate-name", "probe", "-o", "probe.o", "-"],
                           input=SOURCE, cwd=tmp, timeout=60, check=True)
            assert uses_fp(tmp / "probe.o") != soft, target
            subprocess.run(["aarch64-linux-gnu-ld", "-EB", "-static", "-Ttext-segment=0x100000",
                            "-e", "_start", "start.o", "probe.o", "-o", "test"],
                           cwd=tmp, check=True, timeout=30)
            run((tmp / "test").read_bytes())
            print(f"{target} O{level}: all 65536 bfloat16 values passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(sys.argv[1]).resolve(strict=True), sys.argv[2], Path(directory))
