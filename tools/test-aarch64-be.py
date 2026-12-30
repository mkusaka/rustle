"""Execute big-endian scalar AAPCS64 calls and data references in a linked ELF."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN, arm64_const as arm

matrix = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))
base = matrix["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
impl Copy for u64 {}
impl Copy for u32 {}
impl Copy for u16 {}
impl Copy for u8 {}
"""
provider = base.replace(b"rustle_identity", b"provider_identity") + b"""
#[unsafe(no_mangle)] pub static mut DATA: u64 = 0x1020304050607080;
#[unsafe(no_mangle)] pub unsafe extern "C" fn swap(
    a: u8, p: *mut u64, c: u32, d: u64, e: u16, f: u32, g: u16,
    h: u64, i: u8, j: i16, k: i32, n: i8, new: u64,
) -> u64 {
    match a { 0 => return 9, 1 => {}, 2 => return 7, 3 => return 6, 4 => return 5,
              5 => return 8, _ => return 11 }
    match c { 3 => {}, _ => return 10 }
    match d { 4 => {}, _ => return 12 }
    match e { 5 => {}, _ => return 13 }
    match f { 6 => {}, _ => return 14 }
    match g { 7 => {}, _ => return 15 }
    match h { 8 => {}, _ => return 26 }
    match i { 0xf1 => {}, _ => return 17 }
    match j as i64 as u64 { 0xffff_ffff_ffff_a2b3 => {}, _ => return 18 }
    match k as i64 as u64 { 0xffff_ffff_c4d5_e6f7 => {}, _ => return 19 }
    match n as i64 as u64 { 0xffff_ffff_ffff_ff87 => {}, _ => return 20 }
    let old = *p;
    *p = new;
    old
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn prefix(p: *const u16) -> u16 {
    *p
}
"""
caller = base + b"""
unsafe extern "C" {
    static mut DATA: u64;
    fn swap(_a: u8, p: *mut u64, _c: u32, _d: u64, _e: u16, _f: u32, _g: u16,
    h: u64, i: u8, j: i16, k: i32, n: i8, new: u64) -> u64;
    fn prefix(p: *const u16) -> u16;
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn update(out: *mut u32) -> u64 {
    let p = &raw mut DATA;
    *out = prefix(p as *const u16) as u32;
    swap(1, p, 3, 4, 5, 6, 7, 8, 0xf1, 0xa2b3u16 as i16,
         0xc4d5e6f7u32 as i32, 0x87u8 as i8, 0xfedcba9876543210)
}
"""


# Keep the static initializer wide. The strict-alignment targets read and
# update its high byte without assuming that any incoming pointer is aligned.
strict_provider = base.replace(b"rustle_identity", b"provider_identity") + b"""
#[unsafe(no_mangle)] pub static mut DATA: u64 = 0x1020304050607080;
#[unsafe(no_mangle)] pub unsafe extern "C" fn swap(
    a: u8, p: *mut u64, c: u32, d: u64, e: u16, f: u32, g: u16,
    h: u64, i: u8, j: i16, k: i32, n: i8, new: u64,
) -> u64 {
    match a { 0 => return 9, 1 => {}, 2 => return 7, 3 => return 6, 4 => return 5,
              5 => return 8, _ => return 11 }
    match c { 3 => {}, _ => return 10 }
    match d { 4 => {}, _ => return 12 }
    match e { 5 => {}, _ => return 13 }
    match f { 6 => {}, _ => return 14 }
    match g { 7 => {}, _ => return 15 }
    match h { 8 => {}, _ => return 26 }
    match i { 0xf1 => {}, _ => return 17 }
    match j as i64 as u64 { 0xffff_ffff_ffff_a2b3 => {}, _ => return 18 }
    match k as i64 as u64 { 0xffff_ffff_c4d5_e6f7 => {}, _ => return 19 }
    match n as i64 as u64 { 0xffff_ffff_ffff_ff87 => {}, _ => return 20 }
    let old = *(p as *const u8);
    *(p as *mut u8) = new as u8;
    old as u64
}
"""
strict_caller = base + b"""
unsafe extern "C" {
    static mut DATA: u64;
    fn swap(a: u8, p: *mut u64, c: u32, d: u64, e: u16, f: u32, g: u16,
    h: u64, i: u8, j: i16, k: i32, n: i8, new: u64) -> u64;
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn update(_out: *mut u32) -> u64 {
    swap(1, &raw mut DATA, 3, 4, 5, 6, 7, 8, 0xf1, 0xa2b3u16 as i16,
         0xc4d5e6f7u32 as i32, 0x87u8 as i8, 0xfedcba98765432ac)
}
"""


def execute(image, strict):
    assert image[:6] == b"\x7fELF\x02\x02"
    entry, phoff = struct.unpack_from(">QQ", image, 24)
    stride, count = struct.unpack_from(">HH", image, 54)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN)
    cpu.mem_map(0x10000, 0x500000)
    for i in range(count):
        tag, _, start, address, _, length = struct.unpack_from(">IIQQQQ", image, phoff + i * stride)
        if tag == 1 and length:
            cpu.mem_write(address, image[start:start + length])
    for before in ((0x10, 0xac) if strict else (0x1020304050607080, 0xfedcba9876543210)):
        cpu.reg_write(arm.UC_ARM64_REG_SP, 0x80000)
        cpu.reg_write(arm.UC_ARM64_REG_LR, 0x60000)
        cpu.reg_write(arm.UC_ARM64_REG_X0, 0x70000)
        cpu.emu_start(entry, 0x60000, count=2000)
        assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x60000
        assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x80000
        assert cpu.reg_read(arm.UC_ARM64_REG_X0) == before
        if not strict:
            assert cpu.mem_read(0x70000, 4) == struct.pack(">I", before >> 48)


compiler = Path(sys.argv[1]).resolve(strict=True)
flags = ([] if sys.argv[2] == "--llvm-control" else
         ["-Zcodegen-backend=" + str(Path(sys.argv[2]).resolve(strict=True))])
libdir = subprocess.check_output([compiler, "--print", "target-libdir"], text=True).strip()
lld = Path(libdir).parent / "bin/rust-lld"
def check(level, relax, d):
    for os_name in ("linux-gnu", "linux-musl", "netbsd", "hermit", "none-softfloat"):
        strict = os_name in ("hermit", "none-softfloat")
        target = f"aarch64_be-unknown-{os_name}"
        for label, options in (("llvm", []), ("candidate", flags)) if flags else (("llvm", []),):
            for unit, source in (("caller", strict_caller if strict else caller),
                                 ("provider", strict_provider if strict else provider)):
                subprocess.run([compiler, *options, "--target", target, "-Cpanic=abort", "--emit=obj",
                                f"-Copt-level={level}",
                                "--crate-type=lib", "--crate-name", unit, "-o", unit + label + ".o", "-"],
                               env=dict(os.environ, RUSTC_BOOTSTRAP="1"), input=source, cwd=d,
                               timeout=60, check=True)
        for a, b in (("llvm", "candidate"), ("candidate", "llvm"), ("candidate", "candidate")) if flags else (("llvm", "llvm"),):
            subprocess.run([lld, "-flavor", "gnu", *relax, "-static", "--image-base=0x100000",
                            "-e", "update", "caller" + a + ".o", "provider" + b + ".o", "-o", "app"],
                           cwd=d, check=True, timeout=30)
            execute((Path(d) / "app").read_bytes(), strict)
        print(target, level, "ok")


with tempfile.TemporaryDirectory() as directory:
    check(0, [], directory)
    check(3, ["--no-relax"], directory)
