"""Run Windows ARM64 128-bit integer libcalls against a Windows builtins archive."""
import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile

from unicorn import UC_HOOK_CODE, Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn import arm64_const as reg


Runtime = runpy.run_path(str(Path(__file__).with_name("aarch64_coff_runtime.py")))["Runtime"]
SOURCE = b"#![feature(intrinsics, f128)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
impl Copy for i128 {}
impl Copy for u128 {}
impl Copy for bool {}
impl Copy for f128 {}
#[unsafe(no_mangle)] pub extern "C" fn cast_s(a: i128) -> f128 { a as f128 }
#[unsafe(no_mangle)] pub extern "C" fn cast_u(a: u128) -> f128 { a as f128 }
#[unsafe(no_mangle)] pub extern "C" fn narrow_s(a: f128) -> i128 { a as i128 }
#[unsafe(no_mangle)] pub extern "C" fn narrow_u(a: f128) -> u128 { a as u128 }
#[rustc_intrinsic]
pub unsafe fn unchecked_div<T: Copy>(a: T, b: T) -> T;
#[rustc_intrinsic]
pub unsafe fn unchecked_rem<T: Copy>(a: T, b: T) -> T;
#[rustc_intrinsic]
pub fn mul_with_overflow<T: Copy>(a: T, b: T) -> (T, bool);
macro_rules! operations {
    ($ty:ty, $div:ident, $rem:ident, $mul:ident) => {
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn $div(a: $ty, b: $ty) -> $ty {
            unsafe { unchecked_div(a, b) }
        }
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn $rem(a: $ty, b: $ty) -> $ty {
            unsafe { unchecked_rem(a, b) }
        }
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn $mul(a: $ty, b: $ty, flag: *mut bool) -> $ty {
            let (result, overflow) = mul_with_overflow(a, b);
            unsafe { *flag = overflow; }
            result
        }
    };
}
operations!(u128, divu, remu, mulu);
operations!(i128, divs, rems, muls);
"""
MASK = (1 << 64) - 1
MAX = (1 << 128) - 1
FUNCTIONS = [op + suffix for op in ("div", "rem", "mul") for suffix in ("u", "s")]
FUNCTIONS.extend(["cast_s", "cast_u", "narrow_s", "narrow_u"])


def binary128(x):
    if x == 0:
        return 0
    negative, x = int(x < 0), abs(x)
    exp = x.bit_length() - 1
    if exp <= 112:
        mant = x << (112 - exp)
    else:
        unit = 1 << (exp - 112)
        mant, tail = divmod(x, unit)
        mant += int(2 * tail > unit or 2 * tail == unit and mant & 1)
    return (negative << 127) + ((exp + 16382) << 112) + mant


def check(directory, trace):
    helpers = ["__divti3", "__modti3", "__udivti3", "__umodti3",
               "__rust_i128_mulo", "__rust_u128_mulo", "__floattitf",
               "__floatuntitf", "__fixtfti", "__fixunstfti"] if trace else []
    runtime = Runtime(directory.glob("*.o"), FUNCTIONS + helpers)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, 0x800000)
    symbols = {}
    runtime.load(cpu, symbols, [])
    calls = set()

    def record(cpu, address, size, helper):
        calls.add(helper)

    for helper in helpers:
        pc = symbols[helper]
        cpu.hook_add(UC_HOOK_CODE, record, helper, begin=pc, end=pc)

    flag, sp, stop = 0x30000, 0xe0000, 0x40000
    count = 0
    for suffix in ("u", "s"):
        lo, hi = (0, MAX) if suffix == "u" else (-(1 << 127), (1 << 127) - 1)
        pairs = [(0, hi), (hi, 1), (hi, 2), (hi, hi - 1),
                 (1 << 64, 1 << 64), (0x5555555555555555, 0x1111111111111111),
                 ((1 << 121) + 37, (1 << 65) + 3), (123456789, (1 << 99) - 1)]
        if suffix == "s":
            pairs.extend([(lo, 1), (lo, -3), (hi, -2), (-7, 3), (-17, -4), (3, -7)])
        for a, b in pairs:
            q = abs(a) // abs(b)
            if (a < 0) != (b < 0):
                q = -q
            for op, expected in (("div", q), ("rem", a - q * b), ("mul", a * b)):
                name = op + suffix
                for i, x in enumerate([a, a >> 64, b, b >> 64, flag]):
                    cpu.reg_write(reg.UC_ARM64_REG_X0 + i, x & MASK)
                cpu.mem_write(flag, b"\xcd" * 16)
                cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
                cpu.reg_write(reg.UC_ARM64_REG_SP, sp)
                cpu.emu_start(symbols[name], stop, count=100000)
                assert cpu.reg_read(reg.UC_ARM64_REG_PC) == stop
                assert cpu.reg_read(reg.UC_ARM64_REG_SP) == sp
                value = cpu.reg_read(reg.UC_ARM64_REG_X0) | cpu.reg_read(reg.UC_ARM64_REG_X1) << 64
                assert value == expected & MAX, (name, a, b, value, expected & MAX)
                first = int(not lo <= expected <= hi) if op == "mul" else 0xcd
                assert cpu.mem_read(flag, 16) == bytes([first]) + b"\xcd" * 15, (name, a, b, first)
                count += 1
    def call(name):
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        cpu.reg_write(reg.UC_ARM64_REG_SP, sp)
        cpu.emu_start(symbols[name], stop, count=100000)
        assert cpu.reg_read(reg.UC_ARM64_REG_PC) == stop
        assert cpu.reg_read(reg.UC_ARM64_REG_SP) == sp

    for suffix in ("s", "u"):
        lo, hi = (0, MAX) if suffix == "u" else (-(1 << 127), (1 << 127) - 1)
        exact = [0, 1, (1 << 63) - 1, 1 << 64, (1 << 83) + 17, (1 << 112) + 1,
                 (1 << 115) + 8, lo if lo else 1 << 127]
        if suffix == "s":
            exact.extend([-1, -(1 << 64) + 1, -(1 << 122)])
        for value in exact + [hi, (1 << 115) + 4, (1 << 115) + 12]:
            cpu.reg_write(reg.UC_ARM64_REG_X0, value & MASK)
            cpu.reg_write(reg.UC_ARM64_REG_X1, value >> 64 & MASK)
            cpu.reg_write(reg.UC_ARM64_REG_Q0, 0xa5)
            call("cast_" + suffix)
            result = cpu.reg_read(reg.UC_ARM64_REG_Q0)
            assert result == binary128(value), (suffix, value, hex(result), hex(binary128(value)))
            count += 1
        narrow = [(binary128(x), x) for x in exact]
        narrow.extend([(1, 0), (1 << 127, 0), (binary128(hi + 1), hi), (binary128(-1 << 128), lo),
                       (0x7fff << 112, hi), (0xffff << 112, lo), ((0x7fff << 112) + 1, 0)])
        for bits, expected in narrow:
            cpu.reg_write(reg.UC_ARM64_REG_Q0, bits)
            cpu.reg_write(reg.UC_ARM64_REG_X0, 0xa5)
            cpu.reg_write(reg.UC_ARM64_REG_X1, 0xa5)
            call("narrow_" + suffix)
            result = cpu.reg_read(reg.UC_ARM64_REG_X0) | cpu.reg_read(reg.UC_ARM64_REG_X1) << 64
            assert result == expected & MAX, (suffix, hex(bits), result, expected & MAX)
            count += 1
    assert calls == set(helpers), set(helpers) - calls
    return count


def main(args):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        subprocess.run(["ar", "x", args.builtins], cwd=directory, check=True, timeout=60)
        for backend in ((args.plugin,) if args.clif_only else ("llvm", args.plugin)):
            for level in ("0", "3"):
                subprocess.run([args.compiler, "--target", args.target, f"-Zcodegen-backend={backend}",
                                "--crate-type=lib", "--crate-name=arith", "-Cpanic=abort",
                                f"-Copt-level={level}", "--emit=obj", "-o", "arith.o", "-"],
                               cwd=directory, input=SOURCE, check=True, timeout=90)
                print(args.target, Path(backend).name, f"O{level}", check(directory, backend != "llvm"), "cases passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm"), required=True)
    parser.add_argument("--builtins", type=Path, required=True)
    parser.add_argument("--clif-only", action="store_true", help="Skip the stock LLVM caller control")
    args = parser.parse_args()
    for key in ("compiler", "plugin", "builtins"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    main(args)
