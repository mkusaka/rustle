"""Run mixed-bank C ABI probes with Unicorn and the pinned llvm-tools component."""
from itertools import product
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_Q0,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0)

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
TARGETS = ("aarch64-unknown-linux-gnu", "aarch64-apple-darwin", "aarch64-pc-windows-msvc")
CALLER, CALLEE, END, STACK = 0x10000, 0x20000, 0x30000, 0x50000
LAST, FIRST, SECOND = 0xAABBCCDD11223344, 0x556677889900AABB, 0x1122334455667788


def fixture():
    src = [SOURCE.decode(), "#[repr(C)] pub struct Pair { a:u64, b:u64 }",
           "#[repr(C)] pub struct Small { a:u8, b:u8, c:u8 }"]
    cases = []
    for ty, n in product(("f32", "f64"), (2, 3, 4)):
        record = f"H{n}{ty}"
        fields = ",".join(f"f{i}:{ty}" for i in range(n))
        src.append(f"#[repr(C)] pub struct {record} {{ {fields} }}")
        # Distinct quiet NaNs catch accidental FP conversion and lane reversal.
        seed = 0xFFC12340 if ty == "f32" else 0xFFF8000000123400
        values = [seed + i for i in range(n + 1)]
        reads = [("last", "u64", LAST), ("tail", ty, values[0]),
                 ("gp.a", "u64", FIRST), ("gp.b", "u64", SECOND)]
        reads.extend((f"fp.f{i}", ty, values[i + 1]) for i in range(n))
        for k, order in product(range(5, 10), ("gf", "fg", "gsf", "fsg")):
            key = f"{record}_{k}_{order}"
            args = [f"f{i}:{ty}" for i in range(k)] + [f"g{i}:u64" for i in range(7)]
            params = {"g": "gp:Pair", "f": f"fp:{record}", "s": "small:Small"}
            args.extend(params[c] for c in order)
            sig = ",".join(args + [f"tail:{ty}", "last:u64"])
            operands = ["1.0"] * k + list(map(str, range(1, 8)))
            operands.extend("Small{a:11,b:22,c:33}" if c == "s" else c + "p" for c in order)
            call = ",".join(operands + ["tail", "last"])
            for result in (ty, "u64"):
                src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}_{result}(
    sink:extern "C" fn({sig})->{result}, tail:{ty}, last:u64, gp:Pair, fp:{record}
) -> {result} {{ sink({call}) }}
""")
            checks = reads + [("small.c as u64", "u64", 33)] if "s" in order else reads
            for i, (field, result, expected) in enumerate(checks):
                recv = f"read_{key}_{i}"
                src.append(f'#[unsafe(no_mangle)] pub extern "C" fn {recv}({sig})->{result}{{{field}}}')
                cases.append((f"send_{key}_{result}", recv, values, result, expected))
    return "\n".join(src).encode(), cases


def compile_code(compiler, objdump, target, engine, source, *flags):
    cmd = [compiler, "-Zcodegen-backend=" + engine, "--target", target, "-Cpanic=abort",
           "--crate-type=lib", "-O", "-Awarnings", "--emit=obj", *flags, "-o", "mixed.o", "-"]
    if engine == "llvm":
        cmd.insert(1, "-Zmerge-functions=disabled")
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, cwd=cwd, input=source, capture_output=True, timeout=90,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        if result.returncode:
            raise RuntimeError(f"mixed-bank compilation failed for {target}")
        disassembly = subprocess.check_output(
            [objdump, "-dr", "--show-all-symbols", "--disassemble-zeroes", "mixed.o"],
            cwd=cwd, text=True, timeout=30)
    # Only relocation-free executable sections and fixed-width A64 words.
    # Mach-O can place a local section label at the first function address.
    code = {}
    active = None
    for line in disassembly.splitlines():
        if line.startswith("Disassembly of section"):
            active = None
            continue
        label = re.fullmatch(r"([0-9a-f]+) <_?((?:read|send)_\w+)>:", line)
        if label:
            address, name = label.groups()
            if name in code:
                raise AssertionError("duplicate probe symbol")
            active = code[name] = bytearray()
            start = int(address, 16)
            continue
        if active is None or not line.strip() or re.fullmatch(r"[0-9a-f]+ <[^>]+>:", line):
            continue
        word = re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]{8})\s", line)
        if not word or int(word[1], 16) != start + len(active):
            raise AssertionError(f"relocation or noncontiguous code in {name}")
        active.extend(int(word[2], 16).to_bytes(4, "little"))
    if not code or any(not 0 < len(body) < CALLEE - CALLER for body in code.values()):
        raise AssertionError("invalid probe size")
    return code


def execute(caller, callee, values, result):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(CALLER, STACK - CALLER)
    cpu.mem_write(CALLER, bytes(caller))
    cpu.mem_write(CALLEE, bytes(callee))
    cpu.reg_write(UC_ARM64_REG_SP, STACK)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    for i, bits in enumerate([CALLEE, LAST, FIRST, SECOND]):
        cpu.reg_write(UC_ARM64_REG_X0 + i, bits)
    for i, bits in enumerate(values):
        cpu.reg_write(UC_ARM64_REG_Q0 + i, bits)
    cpu.emu_start(CALLER, CALLEE, count=512)
    if cpu.reg_read(UC_ARM64_REG_PC) != CALLEE or cpu.reg_read(UC_ARM64_REG_SP) % 16:
        raise AssertionError("C call did not enter the receiver with a 16-byte aligned stack")
    cpu.emu_start(CALLEE, END, count=512)
    if cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != STACK:
        raise AssertionError("C call did not restore the stack and return")
    if result == "u64":
        return cpu.reg_read(UC_ARM64_REG_X0)
    return cpu.reg_read(UC_ARM64_REG_Q0) & ((1 << int(result[1:])) - 1)


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target in TARGETS:
        stock = compile_code(compiler, objdump, target, "llvm", source)
        rustle = compile_code(compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("send", rustle, stock), ("receive", stock, rustle)):
            for send, recv, values, result, expected in cases:
                if execute(sender[send], receiver[recv], values, result) != expected:
                    raise AssertionError(f"{target} {label} {recv} differs")
        print(f"{target} passed {2 * len(cases)} mixed-bank calls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
