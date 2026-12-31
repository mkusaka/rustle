"""Exercise small ordinary copies, moves and fills without a C runtime."""
import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                UC_ARM64_REG_X1, UC_ARM64_REG_X2)

platform = runpy.run_path(str(Path(__file__).with_name("test-aarch64-volatile-platforms.py")))
fpcr = platform["fpcr"]
DATA = 0x30000
ELF = ("aarch64-unknown-linux-gnu", "aarch64v8r-unknown-none", "aarch64-unknown-none-softfloat")
OBJECTS = ("aarch64-apple-darwin", "aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm")
COUNTS = (0, 1, 2, 3, 7, 8, 15, 16, 17, 23, 24, 31, 32)
OPS = {"copy": "copy_nonoverlapping", "move": "copy", "fill": "write_bytes"}


def fixture(builtin):
    lines = ["#![feature(intrinsics)]"]
    if builtin:
        lines.append("#![feature(compiler_builtins)]\n#![compiler_builtins]")
    lines.extend((fpcr["BASE"].decode(), """
#[rustc_intrinsic] unsafe fn copy_nonoverlapping<T>(s:*const T, d:*mut T, n:usize);
#[rustc_intrinsic] unsafe fn copy<T>(s:*const T, d:*mut T, n:usize);
#[rustc_intrinsic] unsafe fn write_bytes<T>(d:*mut T, value:u8, n:usize);
#[lang = "freeze"] pub unsafe trait Freeze {}
#[lang = "unpin"] pub trait Unpin {}
impl Copy for u8 {}
"""))
    for op, intrinsic in OPS.items():
        for size in ((None,) if builtin else COUNTS):
            name = op if builtin else f"{op}{size}"
            src = "u8" if op == "fill" else "*const u8"
            args = "d, s" if op == "fill" else "s, d"
            count = "n" if builtin else str(size)
            lines.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{name}(d:*mut u8, s:{src}, n:usize) {{
    unsafe {{ {intrinsic}({args}, {count}); }}
}}
""")
    for size in ((97,) if builtin else (3, 16, 31, 32)):
        lines.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_repeat{size}(d:*mut [u8;{size}], v:u8) {{
    unsafe {{ *d = [v; {size}]; }}
}}
""")
    if builtin:
        lines.append("""
#[repr(C)] pub struct Block([u8; 129]);
impl Copy for Block {}
#[unsafe(no_mangle)] pub extern "C" fn send_record(d:&mut Block, s:&Block) { *d = *s; }
""")
    return "\n".join(lines).encode()


def calls(builtin):
    for op in OPS:
        for n in (*COUNTS, 65, 129) if builtin else COUNTS:
            name = "send_" + (op if builtin else f"{op}{n}")
            for skew in (0, 1, 3, 7, 15):
                yield name, n, 32 + skew, 256 + 15 - skew, op == "fill"
            if op == "move":
                for dst, src in ((32, 32), (32, 33), (33, 32)):
                    yield name, n, dst, src, False
    for n in ((97,) if builtin else (3, 16, 31, 32)):
        yield f"send_repeat{n}", n, 33, 0, True
    if builtin:
        yield "send_record", 129, 35, 259, False


def exercise(cpu, addresses, builtin, strict):
    saved = cpu.context_save()
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr - DATA, size)),
                        begin=DATA, end=DATA + 511)
    tests = 0
    for name, n, dst, src, fill in calls(builtin):
        cpu.context_restore(saved)
        memory = bytearray((i * 29 + (i >> 8)) % 256 for i in range(512))
        cpu.mem_write(DATA, bytes(memory))
        cpu.reg_write(UC_ARM64_REG_X0, DATA + dst)
        cpu.reg_write(UC_ARM64_REG_X1, 0xa7 if fill else DATA + src)
        cpu.reg_write(UC_ARM64_REG_X2, n)
        memory[dst:dst + n] = bytes([0xa7]) * n if fill else memory[src:src + n]
        accesses.clear()
        cpu.emu_start(addresses[name], fpcr["END"], count=4096)
        if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
            raise AssertionError((name, n, "invalid return"))
        if cpu.mem_read(DATA, 512) != memory:
            raise AssertionError((name, n, dst, src, "incorrect payload or guards"))
        for action, pos, length in accesses:
            base = src if action == UC_MEM_READ else dst
            if not base <= pos <= base + n - length or (strict and pos % length):
                raise AssertionError((name, n, dst, src, action, pos, length))
        tests += 1
    cpu.hook_del(hook)
    return tests


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    for target in (*ELF, *OBJECTS):
        for builtin in (False, True):
            for level in (0, 3):
                source = fixture(builtin)
                if target in ELF:
                    entry = "send_copy" if builtin else "send_copy1"
                    cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, source, entry, ())
                else:
                    with tempfile.TemporaryDirectory() as cwd:
                        subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", target,
                                        "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                                        "--emit=obj", "-o", "memory.o", "-"],
                                       cwd=cwd, input=source, check=True)
                        cpu, addresses = platform["load"](Path(cwd, "memory.o").read_bytes(), "apple" in target)
                count = exercise(cpu, addresses, builtin, target in ELF[1:])
                print(f"{target} {builtin=} O{level}: {count} ordinary memory cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
