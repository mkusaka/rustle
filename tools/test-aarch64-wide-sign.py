"""Verify binary16 and binary128 sign intrinsics without a target sysroot."""
import argparse
from pathlib import Path
import runpy

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_Q0, UC_ARM64_REG_Q1,
                                UC_ARM64_REG_SP)

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
SOURCE = b"#![feature(f16, f128, intrinsics)]\n" + mixed["SOURCE"] + b"""
#[rustc_intrinsic] fn copysignf16(x:f16,y:f16)->f16;
#[rustc_intrinsic] fn copysignf128(x:f128,y:f128)->f128;
#[rustc_intrinsic] fn fabs<T>(x:T)->T;
#[unsafe(no_mangle)] pub extern "C" fn send_abs16(x:f16)->f16 { fabs(x) }
#[unsafe(no_mangle)] pub extern "C" fn send_abs128(x:f128)->f128 { fabs(x) }
#[unsafe(no_mangle)] pub extern "C" fn send_sign16(x:f16,y:f16)->f16 { copysignf16(x,y) }
#[unsafe(no_mangle)] pub extern "C" fn send_sign128(x:f128,y:f128)->f128 { copysignf128(x,y) }
"""


def patterns(width, full):
    if full and width == 16:
        return range(1 << 16)
    frac = 10 if width == 16 else 112
    unit = 1 << frac
    sign = 1 << (width - 1)
    inf = sign - unit
    values = {0, 1, unit - 1, unit, unit + 1, inf - 1, inf, inf + 1, inf + unit // 2, sign - 1}
    if width == 128:
        # Include every NaN payload bit, crossing the two machine words.
        values.update(inf | (1 << n) for n in range(frac))
        values.update((1 << n) for n in range(127))
    return sorted(values | {v | sign for v in values})


def check(code, width, copy, full):
    name = ("send_sign" if copy else "send_abs") + str(width)
    start, end, sp = 0x10000, 0x20000, 0x30000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
    cpu.mem_map(start, sp - start)
    cpu.mem_write(start, code[name])
    cpu.reg_write(UC_ARM64_REG_LR, end)
    cpu.reg_write(UC_ARM64_REG_SP, sp)
    initial = cpu.context_save()
    sign = 1 << (width - 1)
    poison = ((1 << 128) - 1) ^ ((1 << width) - 1)
    count = 0
    for raw in patterns(width, full):
        for source in ((sign - 1, sign) if copy else (0,)):
            cpu.context_restore(initial)
            cpu.reg_write(UC_ARM64_REG_Q0, raw | poison)
            cpu.reg_write(UC_ARM64_REG_Q1, source)
            cpu.emu_start(start, end, count=128)
            if cpu.reg_read(UC_ARM64_REG_PC) != end or cpu.reg_read(UC_ARM64_REG_SP) != sp:
                raise AssertionError(f"invalid return from {name}")
            actual = cpu.reg_read(UC_ARM64_REG_Q0) & ~poison
            expected = (raw & ~sign) | (source & sign)
            if actual != expected:
                raise AssertionError((name, hex(raw), hex(source), hex(expected), hex(actual)))
            count += 1
    return count


def main(compiler, plugin, exhaustive=False):
    for target in ("aarch64-unknown-none", "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl",
                   "aarch64-apple-darwin", "aarch64-pc-windows-msvc"):
        for level in (0, 3):
            code = mixed["compile_code"](compiler, target, plugin, SOURCE, f"-Copt-level={level}")
            full = exhaustive and target == "aarch64-unknown-none" and level == 3
            count = sum(check(code, width, copy, full) for width in (16, 128) for copy in (False, True))
            print(f"{target} O{level}: {count} bit-preserving sign operations passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--exhaustive", action="store_true",
                        help="also sweep every half input in the bare-metal O3 build")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.exhaustive)
