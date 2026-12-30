"""Compare ARM64 vector shift-insert and saturating doubled products."""
from itertools import product
from pathlib import Path
import runpy
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
forms = [(bits, size//bits, shift) for bits in (8, 16, 32, 64)
         for size in (64, 128) for shift in range(bits)]
forms += [(16, 4, None), (32, 2, None), (32, 1, None)]


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for bits, size in product((8, 16, 32, 64), (64, 128)):
        n = size // bits
        lines.append(f"""#[repr(simd)] pub struct V{n}i{bits}([i{bits};{n}]);
impl Copy for V{n}i{bits} {{}}""".encode())
    for bits, n, shift in forms:
        src = dst = f"V{n}i{bits}"
        if shift is not None:
            op = f"vsli.v{n}i{bits}"
        elif n == 1:
            op, src, dst = "sqdmulls.scalar", "i32", "i64"
        else:
            dst = f"V{n}i{bits*2}"
            op = f"sqdmull.v{n}i{bits*2}"
        extra = ", count:i32" if shift is not None else ""
        arg = f", {shift}" if shift is not None else ""
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn insert_{bits}_{n}_{shift}(out:*mut {dst}, a:*const {src}, b:*const {src}) {{
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}"] fn run(x:{src}, y:{src}{extra})->{dst};
    }}
    unsafe {{ *out=run(*a, *b{arg}); }}
}}
""".encode())
    return b"\n".join(lines)


def execute(code):
    total = 0
    for bits, n, shift in forms:
        name = f"insert_{bits}_{n}_{shift}"
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[name])
        limit = 1 << (bits-1)
        values = [-limit, 1-limit, -3, -1, 0, 1, 3, limit-1]
        cases = list(product(values, repeat=2))
        for i in range(0, len(cases), n):
            chunk = cases[i:i+n]
            for j, lanes in enumerate(zip(*chunk), 1):
                address = 0x20000+16*j
                cpu.mem_write(address, b"".join(x.to_bytes(bits//8,"little",signed=True) for x in lanes))
                cpu.reg_write(UC_ARM64_REG_X0+j, address)
            cpu.reg_write(UC_ARM64_REG_X0, 0x20000)
            cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
            cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
            cpu.emu_start(0x10000, 0x30000, count=4096)
            expected = bytearray()
            for x, y in chunk:
                if shift is None:
                    v = min((1 << (2*bits-1))-1, 2*x*y)
                    expected.extend(v.to_bytes(bits//4,"little",signed=True))
                else:
                    v = (x % (1 << shift)) | (y << shift)
                    expected.extend((v % (1 << bits)).to_bytes(bits//8,"little"))
            actual = cpu.mem_read(0x20000, len(expected))
            if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or expected != actual:
                raise AssertionError((name, chunk, actual.hex(), expected.hex()))
            total += n
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "insert_")
        print("control" if backend == "llvm" else "candidate", execute(code), flush=True)
