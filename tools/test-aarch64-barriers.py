"""Trace AArch64 stdarch barriers and hints without executing wait instructions."""
import argparse
from pathlib import Path
import runpy

from unicorn import UC_HOOK_CODE
from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP

fpcr = runpy.run_path(str(Path(__file__).with_name("test-aarch64-fpcr.py").resolve()))
SCOPES = {"SY": 15, "ST": 14, "LD": 13, "ISH": 11, "ISHST": 10, "ISHLD": 9,
          "NSH": 7, "NSHST": 6, "NSHLD": 5, "OSH": 3, "OSHST": 2, "OSHLD": 1}
HINTS = ("nop", "yield", "wfe", "wfi", "sev", "sevl")


def fixture():
    lines = ["""#![feature(stdarch_arm_barrier, stdarch_arm_hints)]
#![no_std]
use core::arch::aarch64::*;
// No unwinding path is valid here. An accidental call exhausts the harness step limit.
#[unsafe(no_mangle)] pub extern "C" fn _Unwind_Resume(_: *mut u8) -> ! { loop {} }
#[unsafe(no_mangle)] pub extern "C" fn rust_eh_personality(_: i32, _: i32, _: u64, _: *mut u8, _: *mut u8) -> i32 { loop {} }
"""]
    calls = {}
    for op, word in (("dmb", 0xd50330bf), ("dsb", 0xd503309f), ("isb", 0xd50330df)):
        for name, option in SCOPES.items():
            if op != "isb" or name == "SY":
                calls[f"send_{op}_{name}"] = (f"unsafe {{ __{op}({name}) }}", word | option << 8)
    for option, name in enumerate(HINTS):
        calls[f"send_{name}"] = (f"__{name}()", 0xd503201f | option << 5)
    for name, (body, _) in calls.items():
        lines.append(f'#[unsafe(no_mangle)] pub extern "C" fn {name}() {{ {body} }}')
    return "\n".join(lines).encode(), {name: word for name, (_, word) in calls.items()}


def exercise(cpu, addresses, cases):
    initial = cpu.context_save()
    seen = []
    operations = set(fixture()[1].values())

    def step(cpu, pc, size, _):
        word = int.from_bytes(cpu.mem_read(pc, size), "little")
        if word in operations:
            seen.append(word)
            # Record the real opcode and skip it. WFE and WFI may block.
            cpu.reg_write(UC_ARM64_REG_PC, pc + 4)

    hook = cpu.hook_add(UC_HOOK_CODE, step)
    for name, expected in cases.items():
        seen.clear()
        cpu.context_restore(initial)
        cpu.emu_start(addresses[name], fpcr["END"], count=4096)
        if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
            raise AssertionError((name, "invalid return"))
        if seen != [expected]:
            raise AssertionError((name, hex(expected), list(map(hex, seen))))
    cpu.hook_del(hook)
    return len(cases)


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    source, cases = fixture()
    for target in ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl"):
        for level in (0, 3):
            cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, source,
                                          next(iter(cases)), [])
            count = exercise(cpu, addresses, cases)
            print(f"{target} O{level}: {count} linked barrier and hint traces passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
