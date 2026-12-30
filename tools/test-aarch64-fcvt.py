"""Compare NEON rounded integer conversions at ties and saturation boundaries."""
from itertools import product
import math
from pathlib import Path
import runpy
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
forms = list(product("amnp", "su", (32, 64), (0, 64, 128)))


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for bits, size, kind in product((32, 64), (64, 128), "if"):
        n = size//bits
        name = f"V{n}{kind}{bits}"
        lines.append(f"""#[repr(simd)] pub struct {name}([{kind}{bits};{n}]);
impl Copy for {name} {{}}""".encode())
    for mode, sign, bits, size in forms:
        prefix = f"V{size//bits}" if size else ""
        src, dst = prefix+f"f{bits}", prefix+f"i{bits}"
        suffix = f"{dst}.{src}".lower()
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn convert_{mode}{sign}_{bits}_{size}(out:*mut {dst}, a:*const {src}) {{
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.fcvt{mode}{sign}.{suffix}"] fn run(x:{src})->{dst};
    }}
    unsafe {{ *out=run(*a); }}
}}
""".encode())
    return b"\n".join(lines)


def rounded(x, mode, sign, bits):
    if math.isnan(x):
        return 0
    lo = -(1 << (bits-1)) if sign == "s" else 0
    hi = lo + (1 << bits) - 1
    if x <= lo:
        return lo
    if x >= hi:
        return hi
    if mode == "a":
        numerator, denominator = abs(x).as_integer_ratio()
        v = (2*numerator+denominator)//(2*denominator)
        return -v if x < 0 else v
    return {"n": round, "m": math.floor, "p": math.ceil}[mode](x)


def execute(code):
    total = 0
    for mode, sign, bits, size in forms:
        name = f"convert_{mode}{sign}_{bits}_{size}"
        width, lanes = bits//8, size//bits or 1
        fmt = "<f" if bits == 32 else "<d"
        words = [0, 1, int.from_bytes(struct.pack(fmt, math.inf), "little"),
                 int.from_bytes(struct.pack(fmt, math.nan), "little")]
        for x in (0.5, 1, 1.5, 2.5, 2**(bits-1), 2**bits, 2**(bits+1), 4095.5):
            base = int.from_bytes(struct.pack(fmt, x), "little")
            words.extend([base-1, base, base+1])
        words += [v | (1 << (bits-1)) for v in words]
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[name])
        for i in range(0, len(words), lanes):
            chunk = b"".join(v.to_bytes(width,"little") for v in words[i:i+lanes])
            cpu.mem_write(0x20010, chunk)
            cpu.reg_write(UC_ARM64_REG_X0, 0x20000)
            cpu.reg_write(UC_ARM64_REG_X1, 0x20010)
            cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
            cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
            cpu.emu_start(0x10000, 0x30000, count=4096)
            want = b"".join(rounded(x, mode, sign, bits).to_bytes(width,"little",signed=sign=="s")
                            for (x,) in struct.iter_unpack(fmt, chunk))
            actual = cpu.mem_read(0x20000, len(want))
            if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or actual != want:
                raise AssertionError((name, chunk.hex(), actual.hex(), want.hex()))
            total += lanes
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "convert_")
        print("control" if backend == "llvm" else "candidate", execute(code), flush=True)
