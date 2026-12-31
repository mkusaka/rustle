"""Run mixed-bank C ABI probes with Unicorn and native object files."""
from itertools import product
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from unicorn import UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_Q0,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X18)

fresh_cpu = runpy.run_path(str(Path(__file__).with_name("probe_cpu.py")))["fresh_cpu"]

probe_code = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["probe_code"]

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


def compile_code(compiler, target, engine, source, *flags):
    cmd = [compiler, "-Zcodegen-backend=" + engine, "--target", target, "-Cpanic=abort",
           "--crate-type=lib", "-O", "-Awarnings", "--emit=obj", *flags, "-o", "mixed.o", "-"]
    if engine == "llvm":
        cmd.insert(1, "-Zmerge-functions=disabled")
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, cwd=cwd, input=source, capture_output=True, timeout=90,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        if result.returncode:
            raise RuntimeError(f"mixed-bank compilation failed for {target}")
        return probe_code(Path(cwd, "mixed.o").read_bytes(), CALLEE - CALLER)


def execute(caller, callee, values, result, *, shadow=False, reserved_x18=False):
    cpu = fresh_cpu(UC_ARCH_ARM64, UC_MODE_ARM, CALLER, STACK - CALLER)
    cpu.mem_write(CALLER, bytes(caller))
    cpu.mem_write(CALLEE, bytes(callee))
    cpu.reg_write(UC_ARM64_REG_SP, STACK)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    if reserved_x18:
        # A platform register is not a second stack on Trusty and VxWorks.
        cpu.reg_write(UC_ARM64_REG_X18, LAST)
    if shadow:
        shadow_base = END + 0x1000
        cpu.reg_write(UC_ARM64_REG_X18, shadow_base)
    for i, bits in enumerate([CALLEE, LAST, FIRST, SECOND]):
        cpu.reg_write(UC_ARM64_REG_X0 + i, bits)
    for i, bits in enumerate(values):
        cpu.reg_write(UC_ARM64_REG_Q0 + i, bits)
    cpu.emu_start(CALLER, CALLEE, count=512)
    if cpu.reg_read(UC_ARM64_REG_PC) != CALLEE or cpu.reg_read(UC_ARM64_REG_SP) % 16:
        raise AssertionError("C call did not enter the receiver with a 16-byte aligned stack")
    if shadow:
        # Tail transfers retain the original LR. Ordinary calls must
        # save that LR on the Fuchsia shadow stack before the transfer.
        sp = cpu.reg_read(UC_ARM64_REG_X18)
        tail = sp == shadow_base and cpu.reg_read(UC_ARM64_REG_LR) == END
        if not tail and (sp != shadow_base + 8 or int.from_bytes(cpu.mem_read(shadow_base, 8), "little") != END):
            raise AssertionError("missing shadow return address at callee entry")
    if reserved_x18 and cpu.reg_read(UC_ARM64_REG_X18) != LAST:
        raise AssertionError("caller clobbered reserved x18")
    cpu.emu_start(CALLEE, END, count=512)
    if reserved_x18 and cpu.reg_read(UC_ARM64_REG_X18) != LAST:
        raise AssertionError("callee clobbered reserved x18")
    if shadow and cpu.reg_read(UC_ARM64_REG_X18) != shadow_base:
        raise AssertionError("shadow stack was not restored")
    if cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != STACK:
        raise AssertionError("C call did not restore the stack and return")
    if result == "u64":
        return cpu.reg_read(UC_ARM64_REG_X0)
    return cpu.reg_read(UC_ARM64_REG_Q0) & ((1 << int(result[1:])) - 1)


def main(compiler, plugin):
    source, cases = fixture()
    for target in TARGETS:
        stock = compile_code(compiler, target, "llvm", source)
        rustle = compile_code(compiler, target, plugin, source)
        for label, sender, receiver in (("send", rustle, stock), ("receive", stock, rustle)):
            for send, recv, values, result, expected in cases:
                if execute(sender[send], receiver[recv], values, result) != expected:
                    raise AssertionError(f"{target} {label} {recv} differs")
        print(f"{target} passed {2 * len(cases)} mixed-bank calls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
