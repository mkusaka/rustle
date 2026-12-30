"""Compare NEON TBL and TBX for all byte indices and one to four tables."""
from itertools import product
from pathlib import Path
import runpy
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
forms = list(product(("tbl", "tbx"), range(1, 5), (8, 16)))


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for n in (8, 16):
        lines.append(f"""#[repr(simd)] pub struct V{n}([u8;{n}]);
impl Copy for V{n} {{}}""".encode())
    for op, banks, n in forms:
        params = [f"t{i}:V16" for i in range(banks)]
        args = [f"*t{i}" for i in range(banks)]
        if op == "tbx":
            params.insert(0, f"old:V{n}")
            args.insert(0, "*old")
        params.append(f"idx:V{n}")
        args.append("*idx")
        tables = ",".join(f"t{i}:*const V16" for i in range(banks))
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn table_{op}{banks}_{n}(
    dst:*mut V{n}, old:*const V{n}, idx:*const V{n}, {tables}
) {{
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}{banks}.v{n}i8"]
        fn lookup({','.join(params)})->V{n};
    }}
    unsafe {{ *dst = lookup({','.join(args)}); }}
}}
""".encode())
    return b"\n".join(lines)


def execute(code):
    total = 0
    for op, banks, n in forms:
        name = f"table_{op}{banks}_{n}"
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[name])
        table = bytes(range(1, 16*banks+1))
        old = bytes(range(160, 160+n))
        cpu.mem_write(0x20010, old)
        cpu.mem_write(0x20030, table)
        for base in range(0, 256, n):
            indices = [(base+i)*73 % 256 for i in range(n)]
            cpu.mem_write(0x20000, bytes([255])*16)
            cpu.mem_write(0x20020, bytes(indices))
            for j in range(3+banks):
                cpu.reg_write(UC_ARM64_REG_X0+j, 0x20000+16*j)
            cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
            cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
            cpu.emu_start(0x10000, 0x30000, count=4096)
            want = bytes(table[j] if j < len(table) else old[i] if op == "tbx" else 0
                         for i, j in enumerate(indices)) + bytes([255])*(16-n)
            actual = cpu.mem_read(0x20000, 16)
            if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or actual != want:
                raise AssertionError((name, indices, actual.hex(), want.hex()))
            total += n
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "table_")
        print("control" if backend == "llvm" else "candidate", execute(code), flush=True)
