"""Link x86-64 MinGW binary128 arithmetic to locally rebuilt Rust helpers."""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from unicorn import UC_HOOK_CODE, Uc, UC_ARCH_X86, UC_MODE_64
from unicorn import x86_const as reg


def binary64(x):
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def binary128(x):
    bits = binary64(x)
    exponent = bits >> 52 & 2047
    mantissa = bits & ((1 << 52) - 1)
    assert exponent != 0 or not mantissa
    wide = 0 if exponent == 0 else 32767 if exponent == 2047 else exponent + 16383 - 1023
    return ((bits >> 63 << 127) | (wide << 112) | (mantissa << 60)).to_bytes(16, "little")


def load(path):
    raw = path.read_bytes()
    pe, = struct.unpack_from("<I", raw, 60)
    assert raw[pe:pe + 4] == b"PE\0\0"
    machine, nsec = struct.unpack_from("<HH", raw, pe + 4)
    assert machine == 0x8664
    size, = struct.unpack_from("<H", raw, pe + 20)
    optional = pe + 24
    base, = struct.unpack_from("<Q", raw, optional + 24)
    length, = struct.unpack_from("<I", raw, optional + 56)
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(base, (length + 4095) & -4096)
    for i in range(nsec):
        start = optional + size + 40 * i
        addr, count, pos = struct.unpack_from("<III", raw, start + 12)
        if count:
            cpu.mem_write(base + addr, raw[pos:pos + count])
    syms = subprocess.check_output(["x86_64-w64-mingw32-nm", path], text=True).splitlines()
    return cpu, {line.split()[2]: int(line.split()[0], 16) for line in syms
                 if len(line.split()) == 3 and line.split()[1] == "T"}


def main(path):
    cpu, funcs = load(path)
    expected = {"__addtf3", "__subtf3", "__multf3", "__divtf3",
                "__extenddftf2", "__trunctfdf2", "fmaf128", "__rust_u128_mulo"}
    calls = set()

    def record(cpu, address, size, helper):
        calls.add(helper)

    for name in expected:
        pc = funcs[name]
        cpu.hook_add(UC_HOOK_CODE, record, name, begin=pc, end=pc)

    saved, stack, data, stop = 0x1122334455667722, 0x1fff08, 0x100000, 0x110000
    cpu.mem_map(data, 0x100000)

    def call(function):
        cpu.reg_write(reg.UC_X86_REG_RBX, saved)
        cpu.reg_write(reg.UC_X86_REG_RSP, stack)
        cpu.mem_write(stack, stop.to_bytes(8, "little"))
        cpu.emu_start(funcs[function], stop, count=1000000)
        assert cpu.reg_read(reg.UC_X86_REG_RIP) == stop
        assert cpu.reg_read(reg.UC_X86_REG_RSP) == stack + 8
        assert cpu.reg_read(reg.UC_X86_REG_RBX) == saved

    # Windows passes both binary128 inputs indirectly after the hidden
    # result pointer. The fourth argument is an ordinary double in xmm3.
    def arithmetic(left, right, scale, expected):
        cpu.mem_write(data, b"\xcd" * 16 + left + right)
        cpu.reg_write(reg.UC_X86_REG_RCX, data)
        cpu.reg_write(reg.UC_X86_REG_RDX, data + 16)
        cpu.reg_write(reg.UC_X86_REG_R8, data + 32)
        cpu.reg_write(reg.UC_X86_REG_XMM3, binary64(scale))
        call("evaluate")
        assert cpu.reg_read(reg.UC_X86_REG_RAX) == data
        assert cpu.mem_read(data, 16) == expected

    for x, y, z in [(6, 2, 3), (10, 6, 1.5), (1.5, 0.5, 0.5), (-3, 1, -12), (65, 63, 8)]:
        arithmetic(binary128(x), binary128(y), z, binary128((x + y) * z / (x - y)))
    # Distinguish low binary128 bits that would vanish on conversion to
    # f64. The first sum rounds to 2 and the second sum is exact.
    one = 16383 << 112
    arithmetic((one + 1).to_bytes(16, "little"), binary128(1), 1, binary128(2.0**113))
    arithmetic((one + 2).to_bytes(16, "little"), binary128(1), 1,
               (((16383 + 112) << 112) + 1).to_bytes(16, "little"))

    def narrow(raw, expected):
        cpu.mem_write(data, raw)
        cpu.reg_write(reg.UC_X86_REG_RCX, data)
        call("narrow")
        assert cpu.reg_read(reg.UC_X86_REG_XMM0) & ((1 << 64) - 1) == binary64(expected)

    for x in [0.0, -0.0, 1.0, -2.0, 3.25, 2.0**900, 2.0**-900, float("inf")]:
        narrow(binary128(x), x)
    midpoint = one + (1 << 59)
    narrow(midpoint.to_bytes(16, "little"), 1)
    narrow((midpoint + 1).to_bytes(16, "little"), 1 + 2.0**-52)
    narrow(((16383 - 1074) << 112).to_bytes(16, "little"), 2.0**-1074)

    def fused(a, b, c, expected):
        cpu.mem_write(data, b"\xcd" * 16 + b"".join(x.to_bytes(16, "little") for x in (a, b, c)))
        cpu.reg_write(reg.UC_X86_REG_RCX, data)
        cpu.reg_write(reg.UC_X86_REG_RDX, data + 16)
        cpu.reg_write(reg.UC_X86_REG_R8, data + 32)
        cpu.reg_write(reg.UC_X86_REG_R9, data + 48)
        call("fused")
        assert cpu.reg_read(reg.UC_X86_REG_RAX) == data
        assert cpu.mem_read(data, 16) == expected.to_bytes(16, "little")

    two, sign = 16384 << 112, 1 << 127
    largest = (32767 << 112) - 1
    fused(one, two, one, two + (1 << 111))
    # (1 + 2^-112) * (1 - 2^-112) - 1 must retain the exact residual.
    # A separate multiply rounds the product to one and loses it.
    fused(one + 1, one - 2, one | sign, sign | ((16383 - 224) << 112))
    fused(largest, two, largest | sign, largest)
    fused(sign, one, sign, sign)
    fused(1, two, 1, 3)
    limit = (1 << 128) - 1
    for a, b in [(0, limit), (1, limit), (2, (1 << 127) - 1),
                 (2, 1 << 127), (limit, limit), (1 << 64, 1 << 64),
                 (123456789, 987654321 << 79), (1 << 100, 1 << 27)]:
        cpu.mem_write(data, a.to_bytes(16, "little") + b.to_bytes(16, "little") + b"\xcd" * 16)
        cpu.reg_write(reg.UC_X86_REG_RCX, data)
        cpu.reg_write(reg.UC_X86_REG_RDX, data + 16)
        cpu.reg_write(reg.UC_X86_REG_R8, data + 32)
        call("checked_mul")
        assert cpu.reg_read(reg.UC_X86_REG_XMM0) == a * b & limit
        assert cpu.mem_read(data + 32, 16) == bytes([a * b > limit]) + b"\xcd" * 15
    assert calls == expected, expected - calls
    print("MinGW PE64 passed 23 binary128 cases and 8 checked u128 products")


TARGET = "x86_64-pc-windows-gnu"
MANIFEST = """[workspace]
[package]
name="quad"
version="0.1.0"
edition="2024"

[profile.dev]
panic="abort"
debug=0
incremental=false
"""
SOURCE = """#![no_std]
#![feature(f128, core_intrinsics)]
#![allow(internal_features)]
#[panic_handler]
fn abort(_: &core::panic::PanicInfo) -> ! { loop {} }
#[unsafe(no_mangle)]
pub extern "C" fn evaluate(x: f128, y: f128, z: f64) -> f128 {
    let sum = (x + y) * z as f128;
    sum / (x - y)
}
#[unsafe(no_mangle)]
pub extern "C" fn narrow(x: f128) -> f64 { x as f64 }
#[unsafe(no_mangle)]
pub extern "C" fn fused(x: f128, y: f128, z: f128) -> f128 {
    core::intrinsics::fma(x, y, z)
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn checked_mul(a: u128, b: u128, flag: *mut u8) -> u128 {
    let (result, overflow) = a.overflowing_mul(b);
    unsafe { *flag = overflow as u8 };
    result
}
"""


def build(compiler, plugin, directory, ucrt):
    root = Path(subprocess.check_output(
        [compiler, f"-Zcodegen-backend={plugin}", "--print=sysroot"], text=True).strip())
    library = root / "lib/rustlib/src/rust/library"
    (directory / ".cargo").mkdir()
    shutil.copy(library / ".cargo/config.toml", directory / ".cargo")
    (directory / "vendor").symlink_to(library / "vendor")
    (directory / "Cargo.toml").write_text(MANIFEST)
    (directory / "src").mkdir()
    (directory / "src/lib.rs").write_text(SOURCE)
    env = dict(os.environ, RUSTC=str(compiler), RUSTC_BOOTSTRAP="1",
               CARGO_TARGET_DIR=str(directory / "target"),
               CARGO_ENCODED_RUSTFLAGS=f"-Zcodegen-backend={plugin}")
    subprocess.run(["cargo", "build", "--offline", "--target", TARGET,
                    "-Zbuild-std=core,compiler_builtins", "-Zbuild-std-features=compiler-builtins-mem"],
                   cwd=directory, env=env, check=True)
    target = directory / "target" / TARGET / "debug"

    def rlib(name):
        path, = target.rglob(f"lib{name}-*.rlib")
        return path

    # At opt-level 0, a COFF member can also retain references to the
    # unrelated f32/f64 math imports. Resolve them for the linker. Unicorn
    # never loads a CRT DLL, so an actual call through an import must fail.
    crt = ucrt if ucrt else "-lucrt"
    exe = directory / "probe.exe"
    subprocess.run(["x86_64-w64-mingw32-ld", "--gc-sections", "--image-base", "0x400000",
                    "--entry", "evaluate", "-u", "narrow", "-u", "fused", "-u", "checked_mul",
                    rlib("quad"), "--start-group",
                    rlib("core"), rlib("compiler_builtins"), crt, "--end-group", "-o", exe],
                   cwd=directory, check=True)
    main(exe)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--ucrt", type=Path, help="MinGW libucrt.a outside the linker search path")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        build(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True),
              Path(tmp), args.ucrt.resolve(strict=True) if args.ucrt else None)
