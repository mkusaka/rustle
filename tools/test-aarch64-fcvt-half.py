"""Check native scalar binary16 casts without linking or using a reference backend."""
import argparse
from itertools import islice
from pathlib import Path
import runpy
import struct

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X20,
                                UC_ARM64_REG_X21, UC_ARM64_REG_X22)

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
# Source width, destination width and the FCVT encoding with register numbers cleared.
CASTS = ((16, 32, 0x1ee24000), (16, 64, 0x1ee2c000),
         (32, 16, 0x1e23c000), (64, 16, 0x1e63c000))
SOURCE = b"#![feature(f16)]\n" + mixed["SOURCE"] + b"".join(
    f'#[unsafe(no_mangle)] pub extern "C" fn send_{src}_{dst}(x:f{src})->f{dst} {{ x as f{dst} }}\n'.encode()
    for src, dst, _ in CASTS
)
EDGES = (0, 1, 2, 0x1ff, 0x3fe, 0x3ff, 0x400, 0x401, 0x3555, 0x3bff,
         0x3c00, 0x3c01, 0x63ff, 0x7bfe, 0x7bff)
FORMATS = {32: ("<f", 23), 64: ("<d", 52)}


def half(raw):
    return struct.unpack("<e", raw.to_bytes(2, "little"))[0]


def cases(src, dst, exhaustive):
    wide = max(src, dst)
    fmt, fraction = FORMATS[wide]
    infinity = ((1 << (wide - fraction - 1)) - 1) << fraction
    for sign in (0, 1):
        hs, ws = sign << 15, sign << (wide - 1)
        if src == 16:
            patterns = range(0x8000) if exhaustive else (*EDGES, 0x7c00, 0x7c01, 0x7e00, 0x7fff)
            for h in patterns:
                if h > 0x7c00:
                    # Default FPCR quiets a signaling NaN and keeps the payload.
                    result = infinity | ((h & 0x3ff) << (fraction - 10)) | (1 << (fraction - 1))
                else:
                    result = int.from_bytes(struct.pack(fmt, half(h)), "little")
                yield hs | h, ws | result
            continue
        for h in range(0x7c00) if exhaustive else EDGES:
            # Adjacent binary16 midpoints are exact in both source formats.
            # A binary64 value one ULP from a midpoint catches double rounding.
            upper = 65536.0 if h == 0x7bff else half(h + 1)
            mid = int.from_bytes(struct.pack(fmt, (half(h) + upper) / 2), "little")
            yield ws | (mid - 1), hs | h
            yield ws | mid, hs | (h + (h & 1))
            yield ws | (mid + 1), hs | (h + 1)
        for value in (0, 1, 1 << fraction):
            yield ws | value, hs
        yield ws | (infinity - 1), hs | 0x7c00
        yield ws | infinity, hs | 0x7c00
        for payload in (1, 1 << (fraction - 1), (1 << fraction) - 1):
            yield ws | infinity | payload, hs | 0x7e00 | (payload >> (fraction - 10))


def check(code, src, dst, opcode, exhaustive):
    if not any((word & ~0x3ff) == opcode for word, in struct.iter_unpack("<I", code)):
        raise AssertionError(f"missing native FCVT f{src} to f{dst}")
    # Every invocation returns through a five-instruction A64 caller. Feed
    # batches through callee-saved registers to keep the full sweep cheap.
    entry, body, inputs, outputs, top = 0x10000, 0x20000, 0x30000, 0x40000, 0x50000
    loop = struct.pack("<5I",
                       0x3cc10680,  # ldr q0, [x20], #16
                       0x94003fff,  # bl 0x20000
                       0x3c8106a0,  # str q0, [x21], #16
                       0xf10006d6,  # subs x22, x22, #1
                       0x54ffff81)  # b.ne 0x10000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(entry, top - entry)
    cpu.mem_write(entry, loop)
    cpu.mem_write(body, bytes(code))
    cpu.reg_write(UC_ARM64_REG_SP, top)
    cpu.reg_write(UC_ARM64_REG_X20, inputs)
    cpu.reg_write(UC_ARM64_REG_X21, outputs)
    initial = cpu.context_save()
    poison = ((1 << 128) - 1) ^ ((1 << src) - 1)
    mask = (1 << dst) - 1
    count = 0
    samples = cases(src, dst, exhaustive)
    while batch := list(islice(samples, 1024)):
        cpu.context_restore(initial)
        cpu.reg_write(UC_ARM64_REG_X22, len(batch))
        cpu.mem_write(inputs, b"".join((raw | poison).to_bytes(16, "little") for raw, _ in batch))
        cpu.emu_start(entry, entry + len(loop), count=128 * len(batch))
        if (cpu.reg_read(UC_ARM64_REG_PC) != entry + len(loop) or cpu.reg_read(UC_ARM64_REG_SP) != top
                or cpu.reg_read(UC_ARM64_REG_X21) != outputs + 16 * len(batch)):
            raise AssertionError(f"invalid return from f{src} to f{dst}")
        results = cpu.mem_read(outputs, 16 * len(batch))
        for (raw, expected), (bits,) in zip(batch, struct.iter_unpack("<Q8x", results)):
            actual = bits & mask
            if actual != expected:
                raise AssertionError((src, dst, hex(raw), hex(expected), hex(actual)))
        count += len(batch)
    return count


def main(compiler, plugin, exhaustive):
    for target in ("aarch64-unknown-none", "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl",
                   "aarch64-apple-darwin", "aarch64-pc-windows-msvc"):
        for level in (0, 3):
            # Conversion is a base ARMv8-A operation even without FP16 arithmetic.
            code = mixed["compile_code"](compiler, target, plugin, SOURCE, f"-Copt-level={level}",
                                          "-Ctarget-feature=-fp16")
            full = exhaustive and target == "aarch64-unknown-none" and level == 3
            count = sum(check(code[f"send_{src}_{dst}"], src, dst, opcode, full)
                        for src, dst, opcode in CASTS)
            print(f"{target} O{level}: {count} native half casts passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--exhaustive", action="store_true",
                        help="also sweep every binary16 pattern and every finite rounding boundary on bare metal")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.exhaustive)
