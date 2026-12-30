"""Check AArch64 Linux NEON fills against guard bytes around every output."""
from pathlib import Path
import runpy
import sys
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                UC_ARM64_REG_X0, UC_ARM64_REG_X1)

probe = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))


def main(compiler, backend):
    source = probe["SOURCE"] + b"impl Copy for u8 {}\n"
    for n in range(1, 65):
        source += f"""#[unsafe(no_mangle)]
pub unsafe extern "C" fn fill_{n}(out:*mut [u8;{n}], value:u8) {{
    unsafe {{ *out = [value;{n}]; }}
}}
""".encode()
    code = probe["compile_code"](compiler, backend, source, "fill_")
    for n in range(1, 65):
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[f"fill_{n}"])
        for offset in range(16):
            for value in (0, 0x81, 255):
                cpu.mem_write(0x20000, b"Z" * 96)
                cpu.reg_write(UC_ARM64_REG_X0, 0x20001 + offset)
                cpu.reg_write(UC_ARM64_REG_X1, value)
                cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
                cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
                cpu.emu_start(0x10000, 0x30000, count=4096)
                actual = cpu.mem_read(0x20000, 96)
                want = b"Z" * (offset + 1) + bytes([value]) * n + b"Z" * (95 - offset - n)
                if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or actual != want:
                    raise AssertionError((n, offset, value))
    print("3072 AArch64 fills passed")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
