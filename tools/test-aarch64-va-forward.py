"""Check the contiguous Windows ARM64 va_list across an indirect callback."""
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                UC_ARM64_REG_X0, UC_ARM64_REG_X29)

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
ENTRY, VISITOR, END = (mixed[k] for k in ("CALLER", "CALLEE", "END"))
SP = mixed["STACK"] - 0x1000
SENTINEL = 0x123456789abcdef0
VALUES = [0x9988776600000000 + i for i in range(20)]


def fixture():
    source = [h["PRELUDE"], '#[lang="unpin"] pub auto trait Unpin {}']
    source.append('#[lang="unsafe_unpin"] pub unsafe auto trait UnsafeUnpin {}')
    for n in range(1, 11):
        prefix = "".join(f"fixed{i}:u64," for i in range(1, n))
        source.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{n}(
    visit:unsafe extern "C" fn(&mut VaList<'_>), {prefix} mut ap:...
) -> u64 {{
    unsafe {{ visit(&mut ap); va_arg(&mut ap) }}
}}
""")
    for skip in range(10):
        reads = "let _:u64=unsafe{va_arg(ap)};" * skip
        source.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{skip}(ap:&mut VaList<'_>) {{
    {reads}
}}
""")
    return "\n".join(source).encode()


def check(entry, visitor, n, skip):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(ENTRY, mixed["STACK"] - ENTRY)
    cpu.mem_write(ENTRY, bytes(entry))
    cpu.mem_write(VISITOR, bytes(visitor))
    cpu.reg_write(UC_ARM64_REG_SP, SP)
    cpu.reg_write(UC_ARM64_REG_LR, END)
    cpu.reg_write(UC_ARM64_REG_X29, SENTINEL)
    cpu.reg_write(UC_ARM64_REG_X0, VISITOR)
    for i in range(1, 8):
        cpu.reg_write(UC_ARM64_REG_X0 + i, VALUES[i])
    cpu.mem_write(SP, b"".join(x.to_bytes(8, "little") for x in VALUES[8:]))
    cpu.emu_start(ENTRY, VISITOR, count=512)
    if cpu.reg_read(UC_ARM64_REG_PC) != VISITOR or cpu.reg_read(UC_ARM64_REG_SP) % 16:
        raise AssertionError("missing or misaligned callback")
    base = cpu.reg_read(UC_ARM64_REG_X0)
    cursor = int.from_bytes(cpu.mem_read(base, 8), "little")
    if cursor != SP + (n - 8) * 8:
        raise AssertionError((n, skip, "incorrect start of va_list"))
    cpu.emu_start(VISITOR, END, count=512)
    if (cpu.reg_read(UC_ARM64_REG_PC) != END or cpu.reg_read(UC_ARM64_REG_SP) != SP
            or cpu.reg_read(UC_ARM64_REG_X29) != SENTINEL):
        raise AssertionError((n, skip, "frame restoration failed"))
    if cpu.reg_read(UC_ARM64_REG_X0) != VALUES[n + skip]:
        raise AssertionError((n, skip, "wrong value after callback"))


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    target = "aarch64-pc-windows-msvc"
    source = fixture()
    stock, rustle = [mixed["compile_code"](compiler, objdump, target, engine, source)
                     for engine in ("llvm", plugin)]
    for entry, visitor in ((stock, stock), (rustle, stock), (stock, rustle), (rustle, rustle)):
        for n in range(1, 11):
            for skip in range(10):
                check(entry[f"send_{n}"], visitor[f"read_{skip}"], n, skip)
    print("Windows ARM64 passed 400 forwarded va_list calls including 100 LLVM controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
