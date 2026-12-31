"""Cross-call LP64D functions with LLVM and Rustle under RV64 Unicorn."""
from itertools import product
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from unicorn import UC_ARCH_RISCV, UC_MODE_RISCV64
from unicorn.riscv_const import (UC_RISCV_REG_RA, UC_RISCV_REG_PC, UC_RISCV_REG_SP, UC_RISCV_REG_S0,
                                 UC_RISCV_REG_A0, UC_RISCV_REG_FA0, UC_RISCV_REG_MSTATUS)

fresh_cpu = runpy.run_path(str(Path(__file__).with_name("probe_cpu.py")))["fresh_cpu"]

gnu_linker = runpy.run_path(str(Path(__file__).with_name("gnu_linker.py")))["gnu_linker"]

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
CALLER, CALLEE, END, STACK = 0x10000, 0x20000, 0xA0000, 0xD0000
LAST, FIRST, SECOND = 0xAABBCCDD11223344, 0x556677889900AABB, 0x1122334455667788
FP = (0xfff8000012345678, 0xfff8000087654321)


def fixture():
    src = [SOURCE.decode(), "#[repr(C)] pub struct Pair { a:u64, b:u64 }",
           "#[repr(C,align(16))] pub struct Aligned { a:u64, b:u64 }"]
    cases = []
    for n, ty in product(range(1,12), ("Pair","Aligned","u128")):
        key = f"{ty}_{n}"
        args = [f"p{i}:u64" for i in range(n)] + [f"v:{ty}", "last:u64"]
        sig = ",".join(args)
        call = ",".join(["last"] * n + ["v", "last"])
        src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}(sink:extern "C" fn({sig})->u64,last:u64,v:{ty})->u64 {{
    sink({call})
}}
""")
        reads = [("last", LAST)]
        if ty == "u128":
            reads.append(("v as u64", FIRST))
        else:
            reads.extend([("v.a", FIRST), ("v.b", SECOND)])
        for i,(field,expected) in enumerate(reads):
            recv = f"read_{key}_{i}"
            src.append(f'#[unsafe(no_mangle)] pub extern "C" fn {recv}({sig})->u64{{{field}}}')
            cases.append((f"send_{key}", recv, "u64", expected))
    for gp,fp,ty in product((0, 5, 7, 8, 9), range(7,12), ("f64","f32")):
        key = f"float_{gp}_{fp}_{ty}"
        args = [f"p{i}:u64" for i in range(gp)] + [f"d{i}:{ty}" for i in range(fp)] + ["last:u64"]
        sig = ",".join(args)
        call = ",".join(["first"] * gp + ["d0"] * (fp-1) + ["d1", "last"])
        for field,result,expected in (("last","u64",LAST), (f"d{fp-1}",ty,FP[1] if ty=="f64" else FP[1] & 0xffffffff)):
            src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}_{result}(sink:extern "C" fn({sig})->{result},last:u64,first:u64,d0:{ty},d1:{ty})->{result} {{
    sink({call})
}}
#[unsafe(no_mangle)] pub extern "C" fn read_{key}_{result}({sig})->{result}{{{field}}}
""")
            cases.append((f"send_{key}_{result}", f"read_{key}_{result}", result, expected))
    src.append("#[repr(C)] pub struct Floats { a:f64, b:f64 }")
    for gp, fp in product((4,5,6,7,8,9), (6,7,8,9)):
        key = f"mixed_{gp}_{fp}"
        args = [f"p{i}:u64" for i in range(gp)] + [f"d{i}:f64" for i in range(fp)]
        sig = ",".join(args + ["pair:Floats", "wide:u128", "last:u64"])
        call = ",".join(["last"] * gp + ["lo"] * fp + ["Floats{a:lo,b:hi}", "wide", "last"])
        for field,result,expected in (("last", "u64", LAST), ("pair.b","f64",FP[1]),
                                      ("wide", "u128", FIRST | (SECOND << 64))):
            src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}_{result}(
    sink:extern "C" fn({sig})->{result},last:u64,wide:u128,lo:f64,hi:f64
)->{result} {{
    sink({call})
}}
#[unsafe(no_mangle)] pub extern "C" fn read_{key}_{result}({sig})->{result}{{{field}}}
""")
            cases.append((f"send_{key}_{result}", f"read_{key}_{result}", result, expected))
    # LP64D can split a float/integer aggregate between register banks
    # only when both banks have space. Check the next scalar in each bank
    # as well, including the case where a7 holds half the fallback pair.
    for ty, members in (("FloatInt", "f:f64,i:u64"), ("IntFloat", "i:u64,f:f64")):
        src.append(f"#[repr(C)] pub struct {ty} {{ {members} }}")
        for gp, fp in product((6, 7, 8, 9), repeat=2):
            key = f"{ty}_{gp}_{fp}"
            args = [f"p{i}:u64" for i in range(gp)] + [f"d{i}:f64" for i in range(fp)]
            sig = ",".join(args + [f"pair:{ty}", "last:u64", "after:f64"])
            call = ",".join(["first"] * gp + ["lo"] * fp +
                            [f"{ty}{{f:hi,i:second}}", "last", "lo"])
            for result in ("u64", "f64"):
                src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}_{result}(
    sink:extern "C" fn({sig})->{result},last:u64,first:u64,second:u64,lo:f64,hi:f64
)->{result} {{
    sink({call})
}}
""")
            for i, (field, result, expected) in enumerate((
                ("pair.i", "u64", SECOND), ("pair.f", "f64", FP[1]),
                ("last", "u64", LAST), ("after", "f64", FP[0]),
            )):
                recv = f"read_{key}_{i}"
                src.append(f'#[unsafe(no_mangle)] pub extern "C" fn {recv}({sig})->{result}{{{field}}}')
                cases.append((f"send_{key}_{result}", recv, result, expected))
    return "\n".join(src).encode(), cases


def compile_code(compiler, target, engine, source, *, linked=False, opt="3"):
    cmd = [compiler, "-Zcodegen-backend=" + engine, "--target", target, "-Cpanic=abort",
           "--crate-type=lib", "-Copt-level=" + opt, "-Awarnings", "--emit=obj", "-o", "abi.o", "-"]
    if engine == "llvm":
        cmd.insert(1, "-Zmerge-functions=disabled")
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, cwd=cwd, input=source, capture_output=True, timeout=90,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        if result.returncode:
            raise RuntimeError(f"compilation failed for {target}")
        if linked:
            # Keep local adapter relocations and the actual linked CLIF body.
            # An ELF link resolves the RV64 CALL_PLT pair and requires every
            # reference to have a definition in the probe.
            subprocess.run([gnu_linker(target), "-m", "elf64lriscv", "--no-relax", "-Ttext=" + hex(CALLEE),
                            "-e", "0", "abi.o", "-o", "abi.elf"], cwd=cwd, check=True, timeout=30)
        with Path(cwd, "abi.elf" if linked else "abi.o").open("rb") as stream:
            return extract_code(ELFFile(stream), linked)


def extract_code(elf, linked):
    if elf["e_machine"] != "EM_RISCV" or elf.elfclass != 64 or not elf.little_endian:
        raise AssertionError("expected a little-endian RV64 ELF")
    text = elf.get_section_by_name(".text")
    if linked:
        if text["sh_addr"] != CALLEE or not 0 < text["sh_size"] < END - CALLEE:
            raise AssertionError("invalid linked image bounds")
        image = text.data()
    # Every unlinked probe must be executable as-is. Reject relocation
    # sites inside its symbol, including calls to an out-of-line helper.
    fixups = {}
    for section in elf.iter_sections():
        if isinstance(section, RelocationSection):
            fixups.setdefault(section["sh_info"], []).extend(r["r_offset"] for r in section.iter_relocations())
    code = {}
    for symbol in elf.get_section_by_name(".symtab").iter_symbols():
        name = symbol.name
        if not name.startswith(("read_", "send_")):
            continue
        if name in code:
            raise AssertionError("duplicate probe symbol")
        index = symbol["st_shndx"]
        section = elf.get_section(index)
        address, size = symbol["st_value"], symbol["st_size"]
        offset = address - section["sh_addr"]
        if not (section["sh_flags"] & 4 and 0 <= offset < offset + size <= section["sh_size"]):
            raise AssertionError(f"invalid executable range for {name}")
        if any(address <= site < address + size for site in fixups.get(index, ())):
            raise AssertionError(f"unresolved relocation in {name}")
        if linked:
            if section.name != ".text":
                raise AssertionError(f"{name} outside linked text")
            code[name] = (image, address)
        else:
            if size >= CALLEE - CALLER:
                raise AssertionError(f"oversized probe {name}")
            code[name] = section.data()[offset:offset + size]
    if not code:
        raise AssertionError("empty probe object")
    return code


def execute(caller, callee, result, narrow):
    cpu = fresh_cpu(UC_ARCH_RISCV, UC_MODE_RISCV64, CALLER, STACK - CALLER + 4096)
    cpu.mem_write(CALLER, bytes(caller))
    entry = CALLEE
    if isinstance(callee, tuple):
        callee, entry = callee
        assert CALLEE <= entry < CALLEE + len(callee)
    cpu.mem_write(CALLEE, bytes(callee))
    cpu.reg_write(UC_RISCV_REG_MSTATUS, 3 << 13)
    cpu.reg_write(UC_RISCV_REG_SP, STACK)
    cpu.reg_write(UC_RISCV_REG_RA, END)
    cpu.reg_write(UC_RISCV_REG_S0, 0x1BADB002)
    args = [entry, LAST, FIRST, SECOND]
    if result == "record":
        # LP64D indirect returns use a0. The sink pointer moves to a1.
        output = STACK + 128
        args.insert(0, output)
        cpu.mem_write(output - 8, b"!" * 48)
    for i, bits in enumerate(args):
        cpu.reg_write(UC_RISCV_REG_A0 + i, bits)
    for i, bits in enumerate(FP):
        cpu.reg_write(UC_RISCV_REG_FA0 + i, bits | (0xffffffff00000000 if narrow else 0))
    cpu.emu_start(CALLER, entry, count=512)
    if cpu.reg_read(UC_RISCV_REG_PC) != entry or cpu.reg_read(UC_RISCV_REG_SP) % 16:
        raise AssertionError("C call did not enter the receiver with a 16-byte aligned stack")
    cpu.emu_start(entry, END, count=512)
    if cpu.reg_read(UC_RISCV_REG_PC) != END or cpu.reg_read(UC_RISCV_REG_SP) != STACK:
        raise AssertionError("C call did not restore the stack and return")
    if cpu.reg_read(UC_RISCV_REG_S0) != 0x1BADB002:
        raise AssertionError("C call did not restore the frame pointer register")
    if result == "record":
        data = cpu.mem_read(output - 8, 48)
        if data[:8] != b"!" * 8 or data[-8:] != b"!" * 8:
            raise AssertionError("indirect result wrote outside its 32-byte destination")
        return bytes(data[8:-8])
    if result == "u128":
        return cpu.reg_read(UC_RISCV_REG_A0) | (cpu.reg_read(UC_RISCV_REG_A0+1) << 64)
    if result == "u64":
        return cpu.reg_read(UC_RISCV_REG_A0)
    return cpu.reg_read(UC_RISCV_REG_FA0) & ((1 << int(result[1:])) - 1)


def main(compiler, plugin):
    source, cases = fixture()
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl", "riscv64gc-unknown-none-elf"):
        stock = compile_code(compiler, target, "llvm", source)
        rustle = compile_code(compiler, target, plugin, source)
        for label, sender, receiver in (("control",stock,stock),("send", rustle, stock), ("receive", stock, rustle)):
            failed = []
            for send, recv, result, expected in cases:
                actual = execute(sender[send], receiver[recv], result, "f32" in send)
                if actual != expected:
                    failed.append((recv,hex(actual),hex(expected)))
            if failed:
                raise AssertionError(f"{target} {label}: {len(failed)} mismatches, first {failed[0]}")
        print(f"{target} passed {2*len(cases)} cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
