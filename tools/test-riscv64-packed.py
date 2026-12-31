"""Check alignment and byte coverage of RV64 packed field transfers."""
from pathlib import Path
import runpy
import sys

from unicorn import UC_ARCH_RISCV, UC_MODE_RISCV64, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, Uc
from unicorn.riscv_const import (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_PC,
                                 UC_RISCV_REG_RA, UC_RISCV_REG_SP, UC_RISCV_REG_MSTATUS)

abi = runpy.run_path(str(Path(__file__).with_name("test-riscv64-abi.py")))
BASE, END, STACK = (abi[name] for name in ("CALLEE", "END", "STACK"))
DATA = END + 4096


def fixture():
    source = ["#![feature(f16, f128)]", abi["SOURCE"].decode(), """
#[lang = "freeze"] pub unsafe trait Freeze {}
#[lang = "unpin"] pub trait Unpin {}
#[repr(C)] pub struct Pair(u64, u64);
#[repr(C)] pub struct Triple(u64, u64, u64);
"""]
    cases = []
    for ty in ("u16", "i32", "u64", "u128", "f16", "f32", "f64", "f128", "Pair", "Triple"):
        size = {"Pair": 16, "Triple": 24}.get(ty) or int(ty[1:]) // 8
        source.append(f"""
impl Copy for {ty} {{}}
#[repr(C, packed)] pub struct Field{ty} {{ pad:u8, data:{ty} }}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_{ty}(src:*const Field{ty}, dst:*mut Field{ty}) {{
    unsafe {{ (*dst).data = (*src).data; }}
}}
""")
        cases.append(("read_" + ty, size))
    return "\n".join(source).encode(), cases


def check(code, cases):
    cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV64)
    cpu.mem_map(BASE, STACK - BASE + 4096)
    cpu.mem_write(BASE, code[cases[0][0]][0])
    events = []

    def trace(cpu, access, addr, width, value, user):
        events.append((access, addr, width))

    cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, trace, begin=DATA, end=DATA + 255)
    count = 0
    for name, size in cases:
        entry = code[name][1]
        for i in range(8):
            for j in range(8):
                src, dst = DATA + i, DATA + 128 + j
                buf = bytearray(range(256))
                cpu.mem_write(DATA, bytes(buf))
                events.clear()
                for reg, val in ((UC_RISCV_REG_MSTATUS, 3 << 13), (UC_RISCV_REG_SP, STACK),
                                 (UC_RISCV_REG_RA, END), (UC_RISCV_REG_A0, src), (UC_RISCV_REG_A1, dst)):
                    cpu.reg_write(reg, val)
                cpu.emu_start(entry, END, count=5000)
                assert cpu.reg_read(UC_RISCV_REG_PC) == END and cpu.reg_read(UC_RISCV_REG_SP) == STACK
                buf[129 + j:129 + j + size] = buf[1 + i:1 + i + size]
                assert cpu.mem_read(DATA, 256) == buf, (name, i, j)
                reads, writes = [], []
                for access, addr, width in events:
                    assert addr % width == 0, (name, i, j, addr, width)
                    (reads if access == UC_MEM_READ else writes).extend(range(addr, addr + width))
                assert sorted(reads) == list(range(src + 1, src + 1 + size)), (name, i, j, reads)
                assert sorted(writes) == list(range(dst + 1, dst + 1 + size)), (name, i, j, writes)
                count += 1
    return count


def main(compiler, engine):
    source, cases = fixture()
    for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl",
                   "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf"):
        for opt in ("0", "3"):
            code = abi["compile_code"](compiler, target, engine, source, linked=True, opt=opt)
            print(target, "O" + opt, check(code, cases), "packed transfers passed", flush=True)


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
