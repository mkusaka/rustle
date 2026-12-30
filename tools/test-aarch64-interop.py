"""Execute AArch64 C calls across compilers using pyelftools and Unicorn."""
from io import BytesIO
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import UC_ARM64_REG_D0, UC_ARM64_REG_S0, UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
CALLER, CALLEE, END, STACK = 0x10000, 0x20000, 0x30000, 0x50000
TAIL = 0x1248163264128256
TYPES = {
    "Pair": ("a:u64,b:u64", "a:11,b:last", "x.b"),
    "Aligned": ("a:u64,b:u64", "a:11,b:last", "x.b"),
    "Triple": ("a:u32,b:u32,c:u32", "a:10,b:11,c:last as u32", "x.c as u64"),
    "u128": ("", "", "x as u64"),
}


FLOATS = {f"H{n}{ty}": (n, ty) for ty in ("f32", "f64") for n in (2, 3, 4)}


def fixture():
    source = SOURCE.decode()
    for ty, (fields, values, access) in TYPES.items():
        if fields:
            align = ",align(16)" if ty == "Aligned" else ""
            source += f"#[repr(C{align})] pub struct {ty} {{ {fields} }}\n"
        value = f"{ty}{{{values}}}" if fields else "last as u128"
        for count in (5, 6, 7, 8, 9):
            args = ",".join(f"a{i}:u64" for i in range(count))
            prefix = ",".join(str(i + 1) for i in range(count))
            key = f"{ty}_{count}"
            sig = f"{args},x:{ty},tail:u64"
            source += f"""
#[unsafe(no_mangle)] pub extern "C" fn field_{key}({sig}) -> u64 {{ {access} }}
#[unsafe(no_mangle)] pub extern "C" fn tail_{key}({sig}) -> u64 {{ tail }}
#[unsafe(no_mangle)] pub extern "C" fn send_{key}(n:u64, f:extern "C" fn({sig})->u64,last:u64) -> u64 {{
    f({prefix}, {value}, n)
}}
"""
    for name, (n, ty) in FLOATS.items():
        fields = ",".join(f"a{i}:{ty}" for i in range(n))
        values = ",".join(f"a{i}:0." for i in range(n - 1))
        source += f"#[repr(C)] pub struct {name} {{ {fields} }}\n"
        for count in (5, 6, 7, 8, 9):
            args = ",".join(f"a{i}:{ty}" for i in range(count))
            prefix = ",".join(["0."] * count)
            key = f"{name}_{count}"
            sig = f"{args},x:{name},tail:{ty}"
            source += f"""
#[unsafe(no_mangle)] pub extern "C" fn field_{key}({sig}) -> {ty} {{ x.a{n-1} }}
#[unsafe(no_mangle)] pub extern "C" fn tail_{key}({sig}) -> {ty} {{ tail }}
#[unsafe(no_mangle)] pub extern "C" fn send_{key}(n:u64, f:extern "C" fn({sig})->{ty},last:u64) -> {ty} {{
    f({prefix}, {name}{{{values},a{n-1}:last as {ty}}}, n as {ty})
}}
"""
    return source.encode()


def compile_functions(rustc, engine, level):
    with tempfile.TemporaryDirectory() as cwd:
        cmd = [rustc, "-Zcodegen-backend=" + engine, "--target=aarch64-unknown-linux-gnu",
               "--crate-type=lib", "--emit=obj", "-Cpanic=abort", "-Copt-level=" + level,
               "-Awarnings", "-o", "test.o", "-"]
        result = subprocess.run(cmd, cwd=cwd, input=fixture(), capture_output=True, timeout=90,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        if result.returncode:
            raise RuntimeError("AArch64 interoperability fixture compilation failed")
        obj = ELFFile(BytesIO(Path(cwd, "test.o").read_bytes()))
        relocated = {s["sh_info"] for s in obj.iter_sections()
                     if s["sh_type"] in ("SHT_REL", "SHT_RELA") and s.num_relocations()}
        code = {}
        for sym in obj.get_section_by_name(".symtab").iter_symbols():
            if sym.name.startswith(("field_", "tail_", "send_")):
                if sym["st_shndx"] in relocated or sym.name in code:
                    raise AssertionError("relocated or duplicate probe symbol")
                section = obj.get_section(sym["st_shndx"])
                start = sym["st_value"]
                size = sym["st_size"]
                if not 0 < size < CALLEE - CALLER or start + size > section.data_size:
                    raise AssertionError("invalid probe symbol size")
                code[sym.name] = section.data()[start:start + size]
        return code


def execute(caller, callee, ty):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(CALLER, STACK - CALLER)
    cpu.mem_write(CALLER, caller)
    cpu.mem_write(CALLEE, callee)
    cpu.reg_write(UC_ARM64_REG_SP, STACK)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    cpu.reg_write(UC_ARM64_REG_X0, 37 if ty in FLOATS else TAIL)
    cpu.reg_write(UC_ARM64_REG_X1, CALLEE)
    cpu.reg_write(UC_ARM64_REG_X2, 12)
    cpu.emu_start(CALLER, END, count=2048)
    if cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != STACK:
        raise AssertionError("stack pointer not restored")
    if ty in FLOATS:
        if FLOATS[ty][1] == "f32":
            return struct.unpack("<f", cpu.reg_read(UC_ARM64_REG_S0).to_bytes(4, "little"))[0]
        return struct.unpack("<d", cpu.reg_read(UC_ARM64_REG_D0).to_bytes(8, "little"))[0]
    return cpu.reg_read(UC_ARM64_REG_X0)


def main(rustc, plugin):
    passed = 0
    for level in ("0", "3"):
        candidate = compile_functions(rustc, plugin, level)
        stock = compile_functions(rustc, "llvm", level)
        for label, sender, receiver in (("receive", stock, candidate), ("send", candidate, stock)):
            for ty in (*TYPES, *FLOATS):
                for count in (5, 6, 7, 8, 9):
                    key = f"{ty}_{count}"
                    for field, expected in (("field", 12), ("tail", 37 if ty in FLOATS else TAIL)):
                        actual = execute(sender["send_" + key], receiver[field + "_" + key], ty)
                        if actual != expected:
                            raise AssertionError(f"O{level} {label} {key} {field} got {actual}")
                        passed += 1
    print(f"AArch64 cross-compiler calls passed: {passed}")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
