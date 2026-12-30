"""Exercise AArch64 x8 indirect returns with aligned and indirect arguments."""
from itertools import product
from pathlib import Path
import runpy
import struct
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                UC_ARM64_REG_X0, UC_ARM64_REG_X8)

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
CALLER, CALLEE, END, STACK = (mixed[k] for k in ("CALLER", "CALLEE", "END", "STACK"))
INPUT, OUTPUT = 0x34000, 0x38000
WORDS = (0x123456789abcdef0, 0x368acdf789012345, 0x55aa5512fe1328ac, 0x88ffac5511318842)
LEFT, RIGHT, LAST = 0x3748273643526871, 0xffeeddccbbaa0099, 0x554433221100affb


def fixture(aligned):
    src = [mixed["SOURCE"].decode(), """
#[repr(C)] pub struct Big {a:u64,b:u64,c:u64,d:u64}
#[repr(C)] pub struct Pair {a:u64,b:u64}
#[repr(C,align(16))] pub struct Aligned {a:u64,b:u64}
#[repr(C)] pub struct Natural {x:u128}
"""]
    cases = []
    if aligned:
        src[1] = src[1].replace("#[repr(C)] pub struct Big", "#[repr(C,align(32))] pub struct Big")
    kinds = ("Pair", "Aligned", "u128", "Natural")
    for kind, n, first, width in product(kinds, (1, 3, 5, 6, 7, 8, 9, 10), (True, False), (8, 64)):
        key = f"{kind}_{n}_{int(first)}_{width}"
        record = f"x:{kind}"
        blocks = ["big:Big", record] if first else [record, "big:Big"]
        prefix = [f"a{i}:u64" for i in range(n - 1)] + [f"sep:u{width}"]
        args = prefix + blocks + ["last:u64"]
        sig = ",".join(args)
        inputs = [str(i + 1) for i in range(n)] + (["big", "x"] if first else ["x", "big"]) + ["last"]
        value = "x as u64" if kind == "u128" else "x.x as u64" if kind == "Natural" else "x.b"
        src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}(
    sink:extern "C" fn({sig})->Big,big:Big,x:{kind},last:u64
) -> Big {{sink({','.join(inputs)})}}
#[unsafe(no_mangle)] pub extern "C" fn read_{key}({sig}) -> Big {{
    Big{{a:big.a,b:big.d,c:{value},d:last}}
}}
""")
        cases.append((key, LEFT if kind in ("Natural", "u128") else RIGHT))
    return "\n".join(src).encode(), cases


def execute(caller, callee):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(CALLER, STACK - CALLER)
    cpu.mem_write(CALLER, bytes(caller))
    cpu.mem_write(CALLEE, bytes(callee))
    cpu.mem_write(INPUT, struct.pack("<4Q", *WORDS))
    cpu.reg_write(UC_ARM64_REG_SP, STACK)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    cpu.reg_write(UC_ARM64_REG_X8, OUTPUT)
    # x8 is outside the normal bank. x0 is the function pointer, x1
    # addresses the caller-owned by-value copy and x2:x3 hold the record.
    for i, bits in enumerate((CALLEE, INPUT, LEFT, RIGHT, LAST)):
        cpu.reg_write(UC_ARM64_REG_X0 + i, bits)
    cpu.emu_start(CALLER, END, count=512)
    if cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != STACK:
        raise AssertionError("did not return")
    return struct.unpack("<4Q", cpu.mem_read(OUTPUT, 32))


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    for target in mixed["TARGETS"]:
        passed = 0
        for aligned in (False, True):
            source, cases = fixture(aligned)
            stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
            rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
            for label, sender, receiver in (("send", rustle, stock), ("receive", stock, rustle)):
                for key, expected in cases:
                    actual = execute(sender["send_" + key], receiver["read_" + key])
                    if actual != (WORDS[0], WORDS[3], expected, LAST):
                        raise AssertionError(f"{target} {label} {key} {aligned=} differs")
                    passed += 1
        print(f"{target} passed {passed} indirect-return calls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
