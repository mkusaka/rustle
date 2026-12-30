"""Cross-call Windows SIMD argument slots using independent LLVM controls."""
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import Uc, UC_ARCH_X86, UC_MODE_64
from unicorn import x86_const as x86

h = runpy.run_path(str(Path(__file__).with_name("test-x64-aggregate.py")))
SEND, READ, SRC, STOP, STACK = 0x10000, 0x20000, 0x30000, 0x40000, 0x5fff8
BITS = 0xfff80000aabbccdd7faabbcc12345678


def fixture(abi):
    src = ["#![feature(repr_simd)]", h["SOURCE"].decode()]
    cases = []
    for ty, lanes, width in (("u8", 1, 1), ("u32", 1, 4), ("f32", 1, 4), ("u8", 2, 2),
                             ("u16", 2, 4), ("f32", 2, 8), ("u32", 2, 8), ("u16", 4, 8),
                             ("u8", 16, 16), ("f32", 4, 16), ("f64", 2, 16), ("u64", 2, 16)):
        vector = f"V{ty}_{lanes}"
        src.append(f"#[repr(simd)] pub struct {vector}([{ty};{lanes}]); impl Copy for {vector} {{}}")
        for index in (0, 1, 3, 4, 5, 7):
            args = "u64," * index
            named = "".join(f"a{i}:u64," for i in range(index))
            vals = "0," * index
            key = f"{vector}_{index}"
            src.append(f"""
#[unsafe(no_mangle)] pub extern "{abi}" fn read_{key}({named} x:{vector}) -> {vector} {{ x }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:extern "{abi}" fn({args}{vector})->{vector}, src:*const {vector}
) -> {vector} {{ sink({vals}unsafe{{*src}}) }}
""")
            one_int = lanes == 1 and ty.startswith("u")
            result = x86.UC_X86_REG_RAX if one_int else x86.UC_X86_REG_XMM0
            cases.append((key, width, result, index if lanes > 1 else None))
    return "\n".join(src).encode(), cases


def execute(caller, callee, width, result, index):
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(SEND, 0x60000 - SEND)
    cpu.mem_write(SEND, bytes(caller))
    cpu.mem_write(READ, bytes(callee))
    cpu.mem_write(SRC, BITS.to_bytes(16, "little"))
    cpu.mem_write(STACK, STOP.to_bytes(8, "little"))
    cpu.reg_write(x86.UC_X86_REG_RSP, STACK)
    cpu.reg_write(x86.UC_X86_REG_RCX, READ)
    cpu.reg_write(x86.UC_X86_REG_RDX, SRC)
    cpu.emu_start(SEND, READ, count=256)
    assert cpu.reg_read(x86.UC_X86_REG_RIP) == READ
    if index is not None:
        regs = (x86.UC_X86_REG_RCX, x86.UC_X86_REG_RDX, x86.UC_X86_REG_R8, x86.UC_X86_REG_R9)
        if index < len(regs):
            pointer = cpu.reg_read(regs[index])
        else:
            slot = cpu.reg_read(x86.UC_X86_REG_RSP) + 8 * (index + 1)
            pointer = int.from_bytes(cpu.mem_read(slot, 8), "little")
        assert pointer % 16 == 0 and cpu.mem_read(pointer, width) == BITS.to_bytes(16, "little")[:width]
        # A stale copy in a volatile XMM register is not an argument.
        for i in range(6):
            cpu.reg_write(x86.UC_X86_REG_XMM0 + i, 0)
    cpu.emu_start(READ, STOP, count=256)
    assert cpu.reg_read(x86.UC_X86_REG_RIP) == STOP
    assert cpu.reg_read(x86.UC_X86_REG_RSP) == STACK + 8
    return cpu.reg_read(result) & ((1 << (8 * width)) - 1)


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    for target in ("x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu", "x86_64-pc-windows-gnullvm"):
        for abi in ("C", "win64"):
            source, cases = fixture(abi)
            stock = h["compile_code"](compiler, objdump, target, "llvm", source)
            rustle = h["compile_code"](compiler, objdump, target, plugin, source)
            for label, sender, receiver in (("control", stock, stock), ("receive", stock, rustle),
                                            ("send", rustle, stock)):
                for key, width, result, index in cases:
                    actual = execute(sender["send_" + key], receiver["read_" + key], width, result, index)
                    expected = BITS & ((1 << (width * 8)) - 1)
                    if actual != expected:
                        raise AssertionError((target, abi, label, key, hex(actual), hex(expected)))
            print(f"{target} {abi} passed {2*len(cases)} cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
