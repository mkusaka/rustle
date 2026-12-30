"""Link Rust rlibs with GNU ld and execute ARMv8.0 128-bit atomics."""
from pathlib import Path
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

SOURCE = r"""
#![no_std]
#![feature(core_intrinsics)]
#![allow(internal_features)]
use core::intrinsics::{self as ops, AtomicOrdering::SeqCst};

#[unsafe(no_mangle)]
pub unsafe extern "C" fn atomic_probe(p: *mut u128) -> u64 {
    unsafe {
        let initial = u64::MAX as u128;
        ops::atomic_store::<_, { SeqCst }, false>(p, initial);
        if ops::atomic_xadd::<_, _, { SeqCst }>(p, 1u128) != initial { return 1; }
        let next = 1u128 << 64;
        if ops::atomic_load::<_, { SeqCst }, false>(p) != next { return 2; }
        let (old, ok) = ops::atomic_cxchg::<_, { SeqCst }, { SeqCst }>(p, 0, 3);
        if ok || old != next { return 3; }
        let (old, ok) = ops::atomic_cxchg::<_, { SeqCst }, { SeqCst }>(p, next, 7);
        if !ok || old != next { return 4; }
        if ops::atomic_xor::<_, _, { SeqCst }>(p, 5u128) != 7 { return 5; }
        0
    }
}
"""


def execute(binary):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    with binary.open("rb") as stream:
        image = ELFFile(stream)
        entry = image.header.e_entry
        for segment in image.iter_segments():
            if segment.header.p_type != "PT_LOAD":
                continue
            addr = segment.header.p_vaddr
            base = addr & ~4095
            cpu.mem_map(base, (addr - base + segment.header.p_memsz + 4095) & ~4095)
            cpu.mem_write(addr, segment.data())
    data, stack, end = 0x10000, 0x30000, 0x50000
    cpu.mem_map(data, stack - data)
    cpu.mem_write(data, bytes(range(16)))
    cpu.reg_write(UC_ARM64_REG_X0, data)
    cpu.reg_write(UC_ARM64_REG_SP, stack)
    cpu.reg_write(UC_ARM64_REG_LR, end)
    cpu.emu_start(entry, end, count=10000)
    if cpu.reg_read(UC_ARM64_REG_PC) != end or cpu.reg_read(UC_ARM64_REG_SP) != stack:
        raise AssertionError("atomic probe did not return cleanly")
    if cpu.reg_read(UC_ARM64_REG_X0) or int.from_bytes(cpu.mem_read(data, 16), "little") != 2:
        raise AssertionError("incorrect atomic result")


def main(compiler, plugin):
    linker = "aarch64-linux-gnu-ld"
    with tempfile.TemporaryDirectory() as tmp:
        for engine in ("llvm", plugin):
            # Disable external runtime dispatch for the freestanding LLVM control.
            extra = ["-Ctarget-feature=-outline-atomics"] if engine == "llvm" else []
            subprocess.run([compiler, "--crate-type=lib", "--edition=2024", "-O",
                            "--target=aarch64-unknown-linux-gnu", "-Cpanic=abort",
                            "-Zcodegen-backend=" + engine, "-Clinker=" + linker, *extra,
                            "-o", "probe.rlib", "-"], cwd=tmp, input=SOURCE, text=True, check=True)
            subprocess.run([linker, "-static", "-e", "atomic_probe", "-u", "atomic_probe",
                            "--gc-sections", "probe.rlib", "-o", "probe"], cwd=tmp, check=True)
            execute(Path(tmp) / "probe")
    print("AArch64 atomic load, store, add, compare-exchange and xor passed with both backends")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
