"""Check both outcomes of RNDR and RNDRRS by injecting the hardware result."""
import argparse
from pathlib import Path
import runpy

from unicorn import UC_HOOK_CODE
from unicorn import arm64_const as reg

fpcr = runpy.run_path(str(Path(__file__).with_name("test-aarch64-fpcr.py").resolve()))
DATA = 0x30000
OPS = {0xd53b2400: "rndr", 0xd53b2420: "rndrrs"}


def fixture():
    lines = ["""#![feature(link_llvm_intrinsics)]
#![no_std]
#[repr(C)]
struct Tuple { bits: u64, failed: bool }
"""]
    for name in OPS.values():
        lines.append(f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_{name}(out: *mut u64) -> i32 {{
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.{name}"] fn sample() -> Tuple;
    }}
    let value = unsafe {{ sample() }};
    unsafe {{ *out = value.bits }};
    value.failed as i32
}}
""")
    return "\n".join(lines).encode()


def exercise(cpu, addresses):
    initial = cpu.context_save()
    seen = []

    def step(cpu, pc, size, _):
        word = int.from_bytes(cpu.mem_read(pc, size), "little")
        if word & ~31 in OPS:
            seen.append(OPS[word & ~31])
            cpu.reg_write(getattr(reg, f"UC_ARM64_REG_X{word & 31}"), bits)
            cpu.reg_write(reg.UC_ARM64_REG_NZCV, failed << 30)
            cpu.reg_write(reg.UC_ARM64_REG_PC, pc + 4)

    hook = cpu.hook_add(UC_HOOK_CODE, step)
    count = 0
    for name in OPS.values():
        for bits, failed in ((0, 1), (0, 0), (0xfedcba9876543210, 0)):
            cpu.context_restore(initial)
            cpu.mem_write(DATA, b"\x55" * 8)
            cpu.reg_write(reg.UC_ARM64_REG_X0, DATA)
            seen.clear()
            cpu.emu_start(addresses["send_" + name], fpcr["END"], count=4096)
            if cpu.reg_read(reg.UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(reg.UC_ARM64_REG_SP) != fpcr["SP"]:
                raise AssertionError((name, "invalid return"))
            result = int.from_bytes(cpu.mem_read(DATA, 8), "little")
            flag = cpu.reg_read(reg.UC_ARM64_REG_X0) & 0xffffffff
            if seen != [name] or (result, flag) != (bits, failed):
                raise AssertionError((name, bits, failed, seen, result, flag))
            count += 1
    cpu.hook_del(hook)
    return count


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    for target in ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl"):
        for level in (0, 3):
            cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, fixture(), "send_rndr",
                                          ["-Ctarget-feature=+rand"])
            count = exercise(cpu, addresses)
            print(f"{target} O{level}: {count} injected RNDR/RNDRRS checks passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
