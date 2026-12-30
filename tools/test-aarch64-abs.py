"""Compare NEON absolute comparisons and differences on signed and unordered operands."""
from itertools import product
import math
from pathlib import Path
import runpy
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
forms = [f for f in product(("facgt", "facge", "fabd"), (32, 64), (0, 64, 128))
         if f[0] != "fabd" or f[2]]


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for bits, size, kind in product((32, 64), (64, 128), "if"):
        n = size//bits
        name = f"V{n}{kind}{bits}"
        lines.append(f"""#[repr(simd)] pub struct {name}([{kind}{bits};{n}]);
impl Copy for {name} {{}}""".encode())
    for op, bits, size in forms:
        prefix = f"V{size//bits}" if size else ""
        src = prefix + f"f{bits}"
        dst = src if op == "fabd" else prefix + f"i{bits}"
        suffix = (src if op == "fabd" else f"{dst}.{src}").lower()
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn absolute_{op}_{bits}_{size}(out:*mut {dst}, a:*const {src}, b:*const {src}) {{
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}.{suffix}"] fn run(x:{src}, y:{src})->{dst};
    }}
    unsafe {{ *out=run(*a, *b); }}
}}
""".encode())
    return b"\n".join(lines)


def execute(code):
    total = 0
    for op, bits, size in forms:
        name = f"absolute_{op}_{bits}_{size}"
        width, lanes = bits//8, size//bits or 1
        fmt = "<f" if bits == 32 else "<d"
        values = [0., 1., 1.5, 2., 1024., 2.**(-149 if bits == 32 else -1074), math.inf, math.nan]
        values += [-x for x in values]
        pairs = list(product(values, repeat=2))
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[name])
        for i in range(0, len(pairs), lanes):
            chunk = pairs[i:i+lanes]
            for j, xs in enumerate(zip(*chunk)):
                cpu.mem_write(0x20010+j*16, b"".join(struct.pack(fmt, x) for x in xs))
            cpu.reg_write(UC_ARM64_REG_X0, 0x20000)
            cpu.reg_write(UC_ARM64_REG_X1, 0x20010)
            cpu.reg_write(UC_ARM64_REG_X2, 0x20020)
            cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
            cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
            cpu.emu_start(0x10000, 0x30000, count=4096)
            if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000:
                raise AssertionError(name)
            for j, (x, y) in enumerate(chunk):
                got = cpu.mem_read(0x20000+width*j, width)
                if op == "fabd":
                    want = abs(x-y)
                    if math.isnan(want) and math.isnan(struct.unpack(fmt, got)[0]):
                        continue
                    expected = struct.pack(fmt, want)
                else:
                    cond = abs(x) > abs(y) if op == "facgt" else abs(x) >= abs(y)
                    expected = bytes([255 if cond else 0])*width
                if got != expected:
                    raise AssertionError((name, x, y, got.hex(), expected.hex()))
            total += lanes
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "absolute_")
        print("control" if backend == "llvm" else "candidate", execute(code), flush=True)
