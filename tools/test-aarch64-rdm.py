"""Execute signed rounding multiply and accumulate intrinsics against a wide integer oracle."""
from pathlib import Path
from itertools import product
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0)
from elftools.elf.elffile import ELFFile

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
CASES = list(product(("sqrdmulh", "sqrdmlah", "sqrdmlsh"), ((4, 16), (8, 16), (2, 32), (4, 32))))


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", SOURCE]
    for op, (n, bits) in CASES:
        label = f"{op}_v{n}i{bits}"
        args = "x:V,y:V" if op == "sqrdmulh" else "a:V,x:V,y:V"
        call = "*x,*y" if op == "sqrdmulh" else "*a,*x,*y"
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {label}(dst:*mut V{label},a:*const V{label},x:*const V{label},y:*const V{label}) {{
    type V = V{label};
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}.v{n}i{bits}"] fn neon({args})->V;
    }}
    unsafe {{ *dst = neon({call}); }}
}}
#[repr(simd)] pub struct V{label}([i{bits};{n}]);
impl Copy for V{label} {{}}
""".encode())
    return b"\n".join(lines)


def compile_code(compiler, backend, source=None, prefix="sqrd", features="+rdm"):
    with tempfile.TemporaryDirectory() as cwd:
        cmd = [compiler, "-Zcodegen-backend="+backend, "--target=aarch64-unknown-linux-gnu",
               "-Ctarget-feature=" + features, "-Cpanic=abort", "--crate-type=lib", "-O",
               "-Awarnings", "--emit=obj", "-o", "rdm.o", "-"]
        subprocess.run(cmd, cwd=cwd, input=fixture() if source is None else source, check=True, timeout=60)
        with open(Path(cwd)/"rdm.o", "rb") as obj:
            elf = ELFFile(obj)
            # The emulator runs each extracted function independently.
            # No data reference or helper may remain unresolved.
            relocated = {s["sh_info"] for s in elf.iter_sections()
                         if s["sh_type"] == "SHT_RELA" and s.num_relocations()}
            code = {}
            for sym in elf.get_section_by_name(".symtab").iter_symbols():
                if sym.name.startswith(prefix):
                    if sym["st_shndx"] in relocated:
                        raise AssertionError("unexpected relocation in " + sym.name)
                    start = sym["st_value"]
                    section = elf.get_section(sym["st_shndx"])
                    body = section.data()[start:start+sym["st_size"]]
                    code[sym.name] = body
            return code


def execute(code):
    total = 0
    for op, (n, bits) in CASES:
        label = f"{op}_v{n}i{bits}"
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[label])
        fmt = "<" + ("h" if bits == 16 else "i") * n
        scale = 1 << (bits - 1)
        operands = [-scale, -scale+1, -scale//2, -1, 0, 1, scale//2, scale-1]
        triples = list(product(operands, repeat=3))
        for i in range(0, len(triples), n):
            group = triples[i:i+n]
            for j, values in enumerate(zip(*group)):
                cpu.mem_write(0x20010+16*j, struct.pack(fmt, *values))
            for j in range(4):
                cpu.reg_write(UC_ARM64_REG_X0+j, 0x20000+16*j)
            cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
            cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
            cpu.emu_start(0x10000, 0x30000, count=4096)
            if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000:
                raise AssertionError(label)
            actual = struct.unpack(fmt, cpu.mem_read(0x20000, struct.calcsize(fmt)))
            for (a, x, y), got in zip(group, actual):
                acc = 0 if op == "sqrdmulh" else a
                value = acc * scale + (-x if op == "sqrdmlsh" else x) * y
                expected = max(-scale, min(scale-1, (value+scale//2)//scale))
                if got != expected:
                    raise AssertionError((label, a, x, y, expected, got))
                total += 1
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        count = execute(compile_code(compiler, backend))
        print("control" if backend == "llvm" else "candidate", count)
