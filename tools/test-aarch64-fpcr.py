"""Check ARM dynamic rounding and exception flags in a freestanding ELF."""
import argparse
from io import BytesIO
import math
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_FPCR, UC_ARM64_REG_FPSR, UC_ARM64_REG_LR,
                                UC_ARM64_REG_PC, UC_ARM64_REG_Q0, UC_ARM64_REG_SP, UC_ARM64_REG_X18)

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
FORMATS = {16: ("<e", 10), 32: ("<f", 23), 64: ("<d", 52)}
MODES = (round, math.ceil, math.floor, math.trunc)
IXC, IOC = 1 << 4, 1
SHADOW, END, SP = 0x7F0000, 0x800000, 0x810000


def fixture():
    source = ["#![feature(f16, link_llvm_intrinsics, repr_simd, simd_ffi)]", BASE.decode()]
    tests = {}
    for width in FORMATS:
        source.append(f"#[repr(simd)] pub struct V{width}([f{width}; {128 // width}]);")
        for op in ("rint", "nearbyint"):
            for lanes in (1, 128 // width):
                ty = f"f{width}" if lanes == 1 else f"V{width}"
                suffix = f"f{width}" if lanes == 1 else f"v{lanes}f{width}"
                name = op + suffix
                tests["send_" + name] = op, width, lanes
                source.append(f"""
unsafe extern "llvm-intrinsic" {{
    #[link_name = "llvm.{op}.{suffix}"] fn {name}(x:{ty})->{ty};
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{name}(x:{ty})->{ty} {{
    unsafe {{ {name}(x) }}
}}
""")
    return "\n".join(source).encode(), tests


def link(compiler, plugin, linker, target, level, source, entry="send_rintf16", flags=("-Ctarget-feature=-fp16",)):
    with tempfile.TemporaryDirectory() as cwd:
        subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", target,
                        "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                        *flags, "--emit=obj", "-o", "fpcr.o", "-"],
                       cwd=cwd, input=source, check=True)
        # No libc, math library, compiler runtime or startup objects.
        subprocess.run([linker, "--no-undefined", "-static", "-e", entry,
                        "-o", "fpcr.elf", "fpcr.o"], cwd=cwd, check=True)
        elf = ELFFile(BytesIO(Path(cwd, "fpcr.elf").read_bytes()))
    if target.endswith("-softfloat"):
        # A64 groups x111 and x110 (bits 28:25) include SIMD/FP
        # arithmetic and vector-register memory transfers respectively.
        for section in elf.iter_sections():
            if section["sh_flags"] & 4:  # SHF_EXECINSTR
                for word, in struct.iter_unpack("<I", section.data()):
                    if word & 0x0c000000 == 0x0c000000:
                        raise AssertionError((target, section.name, "FP/SIMD instruction", hex(word)))
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, SP - 0x10000)
    for segment in elf.iter_segments():
        if segment["p_type"] == "PT_LOAD":
            cpu.mem_write(segment["p_vaddr"], segment.data())
    cpu.reg_write(UC_ARM64_REG_SP, SP)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    if target == "aarch64-unknown-fuchsia":
        cpu.reg_write(UC_ARM64_REG_X18, SHADOW)
    return cpu, {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}


def encode(fmt, x):
    return int.from_bytes(struct.pack(fmt, x), "little")


def inputs(w):
    fmt, fraction = FORMATS[w]
    inf = encode(fmt, math.inf)
    raw = [0, 1, (1 << fraction) - 1, 1 << fraction, inf - 1, inf,
           inf + 1, inf + (1 << (fraction - 1))]
    for x in (0.5, 1.5, 2.5, 3.5, 2 ** fraction):
        raw.extend(encode(fmt, x) + n for n in (-1, 0, 1))
    return [r | (sign << (w - 1)) for sign in (0, 1) for r in raw]


def reference(raw, w, op, mode):
    fmt, fraction = FORMATS[w]
    x, = struct.unpack(fmt, raw.to_bytes(w // 8, "little"))
    if math.isnan(x):
        quiet = 1 << (fraction - 1)
        return raw | quiet, 0 if raw & quiet else IOC
    if math.isinf(x):
        return raw, 0
    rounded = math.copysign(MODES[mode](x), x)
    return encode(fmt, rounded), IXC if op == "rint" and rounded != x else 0


def check(cpu, initial, address, name, op, w, lanes, shadow):
    count = 0
    raw = inputs(w)
    mask = (1 << (w * lanes)) - 1
    for mode in range(4):
        for offset in range(0, len(raw), lanes):
            values = (raw + raw)[offset:offset + lanes]
            packed = expected = 0
            flags = 2  # Existing divide-by-zero status must survive.
            for lane, bits in enumerate(values):
                result, status = reference(bits, w, op, mode)
                flags |= status
                expected |= result << (w * lane)
                packed |= bits << (w * lane)
            cpu.context_restore(initial)
            cpu.reg_write(UC_ARM64_REG_FPCR, mode << 22)
            cpu.reg_write(UC_ARM64_REG_FPSR, 2)
            cpu.reg_write(UC_ARM64_REG_Q0, packed)
            cpu.emu_start(address, END, count=1024)
            if cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != SP:
                raise AssertionError(f"invalid return from {name}")
            if shadow and cpu.reg_read(UC_ARM64_REG_X18) != SHADOW:
                raise AssertionError(f"shadow stack leaked from {name}")
            if cpu.reg_read(UC_ARM64_REG_FPCR) != mode << 22:
                raise AssertionError(f"FPCR modified by {name}")
            actual = cpu.reg_read(UC_ARM64_REG_Q0) & mask
            status = cpu.reg_read(UC_ARM64_REG_FPSR) & 0x1f
            if actual != expected or status != flags:
                raise AssertionError((name, mode, hex(packed), hex(expected), hex(actual), flags, status))
            count += lanes
    return count


def main(compiler, plugin, linker):
    source, tests = fixture()
    for target in ("aarch64-unknown-none", "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl",
                   "aarch64-unknown-fuchsia"):
        for level in (0, 3):
            cpu, addresses = link(compiler, plugin, linker, target, level, source)
            initial = cpu.context_save()
            count = sum(check(cpu, initial, addresses[name], name, *params, target == "aarch64-unknown-fuchsia")
                        for name, params in tests.items())
            print(f"{target} O{level}: {count} dynamic rounding results and status checks passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
