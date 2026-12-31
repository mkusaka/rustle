"""Execute big-endian scalar AAPCS64 calls and data references in a linked ELF."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN, arm64_const as arm

gnu_linker = runpy.run_path(str(Path(__file__).with_name("gnu_linker.py")))["gnu_linker"]

matrix = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))
base = matrix["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
impl Copy for u64 {}
impl Copy for u32 {}
impl Copy for u16 {}
impl Copy for u8 {}
impl Copy for f32 {}
"""
records = base + b"""
#[lang="f16b"] #[repr(transparent)] pub struct BFloat(u16);
#[repr(C)] pub struct Word(u32, u16, u16);
#[repr(C)] pub struct Pair(u32, u16, u16, u64);
#[repr(C)] pub struct Three(u8, u8, u8);
#[repr(C)] pub struct Half(u16, u16);
#[repr(C)] pub struct Tail(u32, u32, u32);
"""
provider = records.replace(b"rustle_identity", b"provider_identity") + b"""
#[unsafe(no_mangle)] pub extern "C" fn bfloat(
    a: BFloat, _: BFloat, _: BFloat, _: BFloat, _: BFloat, _: BFloat, _: BFloat, h: BFloat,
    i: BFloat, selector: u8,
) -> BFloat {
    match selector { 0 => a, 1 => h, _ => i }
}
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
#[unsafe(no_mangle)] pub unsafe extern "C" fn measure(
    a: f32, p: *mut f32, b: f64, _x1: u32, _x2: u16, _x3: u8, _x4: u64,
    _x5: u8, _x6: u8, x7: u8, c: f32, d: f64, e: f32, f: f64, g: f32, h: f64, stack: u16,
) -> f64 {
    match x7 { 0xf1 => {}, _ => return 1.0 }
    match stack { 0x8123 => {}, _ => return 2.0 }
    match b as u32 { 2 => {}, _ => return 3.0 }
    match c as u32 { 3 => {}, _ => return 4.0 }
    match d as u32 { 4 => {}, _ => return 5.0 }
    match e as u32 { 5 => {}, _ => return 6.0 }
    match f as u32 { 6 => {}, _ => return 7.0 }
    match g as u32 { 7 => {}, _ => return 8.0 }
    *p = a;
    h
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn spill(
    out: *mut f64, _a: f32, _b: f64, _c: f32, _d: f64, _e: f32, _f: f64, _g: f32, _h: f64,
    i: f32, x1: u8, j: f64, _x2: u32, _x3: u32, _x4: u32, _x5: u32, _x6: u32, x7: u32,
    y: u16, z: f32,
) -> f32 {
    match x1 { 0xab => {}, _ => return 2.0 }
    match x7 { 0x76543210 => {}, _ => return 3.0 }
    match y { 0x4321 => {}, _ => return 4.0 }
    match z as u32 { 77 => {}, _ => return 5.0 }
    *out = j;
    i
}
#[unsafe(no_mangle)] pub extern "C" fn compact(x: Three, y: Half) -> Tail {
    Tail(x.0 as u32, x.2 as u32, y.1 as u32)
}
#[unsafe(no_mangle)] pub extern "C" fn fragment(
    _a: u8, _b: u8, _c: u8, _d: u8, _e: u8, _f: u8, _g: u8, x: Tail, last: Half,
) -> Three {
    match x.2 { 0xa9b8 => {}, _ => return Three(0, 0, 0) }
    Three(x.0 as u8, x.1 as u8, last.1 as u8)
}
#[unsafe(no_mangle)] pub extern "C" fn flip(x: Word) -> Word {
    Word(x.0, x.2, x.1)
}
#[unsafe(no_mangle)] pub extern "C" fn combine(x: Pair, y: Word) -> Pair {
    Pair(y.0, x.1, y.2, x.3)
}
#[unsafe(no_mangle)] pub extern "C" fn boundary(
    _a: u8, _b: u8, _c: u8, _d: u8, _e: u8, _f: u8, g: u8, x: Pair, last: u16,
) -> Pair {
    match g { 7 => {}, _ => return Pair(0, 0, 0, 0) }
    match last { 0x9845 => {}, _ => return Pair(0, 0, 0, 0) }
    x
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn fraction(p: *const f32) -> f32 { *p }
#[unsafe(no_mangle)] pub unsafe extern "C" fn prefix(p: *const u16) -> u16 {
    *p
}
"""
caller = records + b"""
unsafe extern "C" {
    static mut DATA: u64;
    fn bfloat(a: BFloat, b: BFloat, c: BFloat, d: BFloat, e: BFloat, f: BFloat, g: BFloat,
              h: BFloat, i: BFloat, selector: u8) -> BFloat;
    fn compact(x: Three, y: Half) -> Tail;
    fn fragment(a: u8, b: u8, c: u8, d: u8, e: u8, f: u8, g: u8, x: Tail, last: Half) -> Three;
    fn flip(x: Word) -> Word;
    fn combine(x: Pair, y: Word) -> Pair;
    fn boundary(a: u8, b: u8, c: u8, d: u8, e: u8, f: u8, g: u8, x: Pair, last: u16) -> Pair;
    fn swap(_a: u8, p: *mut u64, _c: u32, _d: u64, _e: u16, _f: u32, _g: u16,
    h: u64, i: u8, j: i16, k: i32, n: i8, new: u64) -> u64;
    fn prefix(p: *const u16) -> u16;
    fn fraction(p: *const f32) -> f32;
    fn spill(out: *mut f64, a: f32, b: f64, c: f32, d: f64, e: f32, f: f64, g: f32, h: f64,
        i: f32, x1: u8, j: f64, x2: u32, x3: u32, x4: u32, x5: u32, x6: u32, x7: u32,
        y: u16, z: f32) -> f32;
    fn measure(a: f32, p: *mut f32, b: f64, x1: u32, x2: u16, x3: u8, x4: u64,
        x5: u8, x6: u8, x7: u8, c: f32, d: f64, e: f32, f: f64, g: f32, h: f64, stack: u16) -> f64;
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn update(
    out: *mut u32, small: *mut f32, large: *mut f64, copy: *mut f32,
    wide: *mut f64, narrow: *mut f32, pair: *mut Pair,
) -> u64 {
    // Preserve NaN payloads and signed zero in h0, h7 and the right-justified stack slot.
    macro_rules! bf {
        ($index:expr) => {
            bfloat(BFloat(0x7fa1), BFloat(1), BFloat(2), BFloat(3), BFloat(4), BFloat(5),
                   BFloat(6), BFloat(0x8000), BFloat(0xffc5), $index).0
        }
    }
    match bf!(0) { 0x7fa1 => {}, _ => return 51 }
    match bf!(1) { 0x8000 => {}, _ => return 52 }
    match bf!(2) { 0xffc5 => {}, _ => return 53 }
    let tail = compact(Three(0x91, 0x72, 0xf3), Half(0xc7d6, 0xa9b8));
    let sample = fragment(1, 2, 3, 4, 5, 6, 7, tail, Half(0x9371, 0x46bc));
    match sample.0 { 0x91 => {}, _ => return 41 }
    match sample.1 { 0xf3 => {}, _ => return 42 }
    match sample.2 { 0xbc => {}, _ => return 43 }
    let word = flip(Word(0x12345678, 0xabcd, 0x9876));
    let value = combine(Pair(1, 0x2468, 3, 0x9988776655443322), word);
    *pair = boundary(1, 2, 3, 4, 5, 6, 7, value, 0x9845);
    let arg = *narrow;
    *narrow = 0.0;
    *narrow = spill(wide, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, arg, 0xab,
                    2871.375, 2, 3, 4, 5, 6, 0x76543210, 0x4321, 77.125);
    *large = measure(123.75, small, 2.25, 1, 2, 3, 4, 5, 6, 0xf1, 3.0, 4.0,
                     5.0, 6.0, 7.0, 123456.875, 0x8123);
    *copy = fraction(small);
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
        cpu.reg_write(arm.UC_ARM64_REG_X1, 0x70004)
        cpu.reg_write(arm.UC_ARM64_REG_X2, 0x70008)
        cpu.reg_write(arm.UC_ARM64_REG_X3, 0x70010)
        cpu.reg_write(arm.UC_ARM64_REG_X4, 0x70018)
        cpu.reg_write(arm.UC_ARM64_REG_X5, 0x70020)
        cpu.reg_write(arm.UC_ARM64_REG_X6, 0x70030)
        # The ninth FP argument must preserve a signaling NaN payload
        # and the sign bit of zero when passed through the stack.
        raw = 0x7fa12345 if before == 0x1020304050607080 else 0x80000000
        cpu.mem_write(0x70020, struct.pack(">I", raw))
        cpu.emu_start(entry, 0x60000, count=2000)
        assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x60000
        assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x80000
        assert cpu.reg_read(arm.UC_ARM64_REG_X0) == before
        if not strict:
            assert cpu.mem_read(0x70030, 16) == bytes.fromhex("12345678 2468 abcd 9988776655443322")
            assert cpu.mem_read(0x70018, 12) == struct.pack(">dI", 2871.375, raw)
            assert cpu.mem_read(0x70000, 20) == struct.pack(
                ">Ifdf", before >> 48, 123.75, 123456.875, 123.75)


compiler = Path(sys.argv[1]).resolve(strict=True)
flags = ([] if sys.argv[2] == "--llvm-control" else
         ["-Zcodegen-backend=" + str(Path(sys.argv[2]).resolve(strict=True))])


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
            subprocess.run([gnu_linker(target), "-EB", *relax, "-static", "-Ttext-segment=0x100000",
                            "-e", "update", "caller" + a + ".o", "provider" + b + ".o", "-o", "app"],
                           cwd=d, check=True, timeout=30)
            execute((Path(d) / "app").read_bytes(), strict)
        print(target, level, "ok")


with tempfile.TemporaryDirectory() as directory:
    check(0, [], directory)
    check(3, ["--no-relax"], directory)
