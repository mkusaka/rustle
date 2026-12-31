"""Exercise direct memory declarations using only generated AArch64 code."""
import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile

from unicorn import UC_HOOK_BLOCK, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                UC_ARM64_REG_X1, UC_ARM64_REG_X2)

platform = runpy.run_path(str(Path(__file__).with_name("test-aarch64-volatile-platforms.py")))
fpcr = platform["fpcr"]
DATA = 0x30000
ELF = ("aarch64-unknown-linux-gnu", "aarch64v8r-unknown-none", "aarch64-unknown-none-softfloat")
OBJECTS = ("aarch64-apple-darwin", "aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm")


def declarations():
    for length in (32, 64):
        for op in ("cpy", "move", "set"):
            for form in ("plain", "inline", "atomic"):
                if form == "inline" and op == "move":
                    continue
                suffix = ".p0" if op == "set" else ".p0.p0"
                variant = {"plain": "", "inline": ".inline", "atomic": ".element.unordered.atomic"}[form]
                symbol = f"llvm.mem{op}{variant}{suffix}.i{length}"
                args = "u8" if op == "set" else "*const u8"
                flag = "u32" if form == "atomic" else "bool"
                ident = f"{form}_{op}{length}"
                decl = f"""
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{symbol}"]
    fn {ident}(d:*mut u8, s:{args}, n:u{length}, flag:{flag});
}}
"""
                yield ident, decl, op, form, length, args


def fixture():
    lines = ["#![feature(link_llvm_intrinsics)]", fpcr["BASE"].decode()]
    cases = {}
    for ident, decl, op, form, length, src in declarations():
        lines.append(decl)
        for flag in (1, 2, 4, 8) if form == "atomic" else ("true", "false"):
            for fixed in (0, 1, 17, 65, 129) if form == "inline" else (None,):
                name = f"send_{ident}_{flag}_{fixed}"
                n = fixed if fixed is not None else "n"
                lines.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {name}(d:*mut u8, s:{src}, n:u{length}) {{
    unsafe {{ {ident}(d, s, {n}, {flag}); }}
}}
""")
                cases[name] = op, form, flag, fixed
    return "\n".join(lines).encode(), cases


def exercise(cpu, addresses, cases):
    initial = cpu.context_save()
    accesses = []
    blocks = set()
    memory = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                          lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr - DATA, size)),
                          begin=DATA, end=DATA + 511)
    trace = cpu.hook_add(UC_HOOK_BLOCK, lambda cpu, start, size, ctx: blocks.add(start + size - 4))
    tests = 0
    for name, (op, form, flag, fixed) in cases.items():
        width = flag if form == "atomic" else 1
        fill = op == "set"
        pairs = [(32 + width, 256 + width)]
        if op == "move":
            pairs += [(32, 32), (32 + width, 32), (32, 32 + width)]
        blocks.clear()
        lengths = [fixed] if fixed is not None else [n * width for n in (0, 1, 2, 7, 19)]
        for n in lengths:
            for dst, src in pairs:
                cpu.context_restore(initial)
                expected = bytearray((i * 29 + (i >> 8)) % 256 for i in range(512))
                cpu.mem_write(DATA, bytes(expected))
                cpu.reg_write(UC_ARM64_REG_X0, DATA + dst if n else 0)
                cpu.reg_write(UC_ARM64_REG_X1, 0xb7 if fill else DATA + src if n else 0)
                cpu.reg_write(UC_ARM64_REG_X2, n if fixed is None else 317)
                expected[dst:dst+n] = bytes([0xb7]) * n if fill else expected[src:src+n]
                accesses.clear()
                cpu.emu_start(addresses[name], fpcr["END"], count=4096)
                if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
                    raise AssertionError((name, n, "invalid return"))
                if cpu.mem_read(DATA, 512) != expected:
                    raise AssertionError((name, n, dst, src, "incorrect payload or guards"))
                if flag != "false":
                    required = [(UC_MEM_WRITE, dst + i, width) for i in range(0, n, width)]
                    if not fill:
                        required += [(UC_MEM_READ, src + i, width) for i in range(0, n, width)]
                    if sorted(accesses) != sorted(required):
                        raise AssertionError((name, n, dst, src, accesses[:5]))
                tests += 1
        if form == "inline":
            # BL and BLR terminate basic blocks. Both are forbidden here.
            for address in blocks:
                word = int.from_bytes(cpu.mem_read(address, 4), "little")
                if word & 0xfc000000 == 0x94000000 or word & 0xfffffc1f == 0xd63f0000:
                    raise AssertionError((name, "unexpected inline call", hex(word)))
    cpu.hook_del(memory)
    cpu.hook_del(trace)
    return tests


def reject_invalid(compiler, plugin):
    for symbol, flag_ty, args, expected in (
        ("llvm.memcpy.element.unordered.atomic.p0.p0.i64", "u32", "n, 3", "constant element size"),
        ("llvm.memcpy.element.unordered.atomic.p0.p0.i64", "u32", "n, flag", "constant element size"),
        ("llvm.memcpy.inline.p0.p0.i64", "bool", "n, false", "constant length"),
        ("llvm.memcpy.p0.p0.i64", "bool", "n, flag", "invalid signature"),
    ):
        source = b"#![feature(link_llvm_intrinsics)]\n" + fpcr["BASE"] + f"""
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{symbol}"] fn bad(d:*mut u8, s:*const u8, n:u64, flag:{flag_ty});
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_bad(d:*mut u8, s:*const u8, n:u64, flag:{flag_ty}) {{
    unsafe {{ bad(d, s, {args}); }}
}}
""".encode()
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", ELF[0],
                                     "--crate-type=lib", "-Cpanic=abort", "-Awarnings", "-Zmir-opt-level=0",
                                     "--emit=obj", "-o", "bad.o", "-"], input=source, capture_output=True, cwd=cwd)
            if (result.returncode != 1 or Path(cwd, "bad.o").exists() or expected.encode() not in result.stderr
                    or symbol.encode() not in result.stderr):
                raise AssertionError((symbol, expected, result.stderr[:300]))
    print("4 malformed memory declarations rejected", flush=True)


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    reject_invalid(compiler, plugin)
    source, cases = fixture()
    for target in (*ELF, *OBJECTS):
        for level in (0, 3):
            if target in ELF:
                cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, source, next(iter(cases)), ())
            else:
                with tempfile.TemporaryDirectory() as cwd:
                    subprocess.run([compiler, "-Zcodegen-backend=" + plugin, "--target", target,
                                    "--crate-type=lib", "-Cpanic=abort", "-Awarnings", f"-Copt-level={level}",
                                    "--emit=obj", "-o", "memory.o", "-"],
                                   cwd=cwd, input=source, check=True)
                    cpu, addresses = platform["load"](Path(cwd, "memory.o").read_bytes(), "apple" in target)
            count = exercise(cpu, addresses, cases)
            print(f"{target} O{level}: {count} direct memory cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
