"""Compare AArch64 and RV64 .stack_sizes to actual SP changes, including expanded tail calls."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![no_std]
#![feature(explicit_tail_calls, rust_tail_cc)]
#![allow(incomplete_features)]
unsafe extern "C" { fn sample(ptr: *mut u8) -> usize; }
#[unsafe(no_mangle)]
pub extern "C" fn leaf(x: usize) -> usize { x.wrapping_add(1) }
#[unsafe(no_mangle)]
pub extern "C" fn bigger(origin: usize) -> usize {
    let mut bytes = core::mem::MaybeUninit::<[u8; 1536]>::uninit();
    origin.wrapping_sub(unsafe { sample(bytes.as_mut_ptr().cast()) })
}
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn target(measured: usize, _: usize, _: usize, _: usize, _: usize, _: usize,
    _: usize, _: usize, _: usize, _: usize, _: usize, _: usize, _: usize, _: usize) -> usize {
    measured
}
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn transfer(origin: usize) -> usize {
    let sp = unsafe { sample(core::ptr::null_mut()) };
    become target(origin.wrapping_sub(sp), 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14)
}
#[unsafe(no_mangle)]
pub extern "C" fn bridge() -> usize {
    let origin = unsafe { sample(core::ptr::null_mut()) };
    core::hint::black_box(transfer(origin))
}
#[unsafe(no_mangle)]
pub extern "C" fn discarded() {}
"""

CALLER = r"""
#include <stdio.h>
#if defined(__riscv)
__asm__(".text\n.global sample\n.type sample,@function\nsample: mv a0,sp; ret\n");
#else
__asm__(".text\n.global sample\n.type sample,%function\nsample: mov x0,sp; ret\n");
#endif
extern unsigned long sample(void *), bigger(unsigned long), bridge(void), leaf(unsigned long);
int main(void) {
    unsigned long origin = sample(NULL);
    unsigned long actual = bigger(origin);
    unsigned long grown = bridge();
    if (leaf(41) != 42) return 1;
    printf("%lu %lu\n", actual, grown);
}
"""


def decode(data):
    records = {}
    while data:
        if len(data) < 9:
            raise SystemExit("Truncated stack size record")
        address = int.from_bytes(data[:8], "little")
        data = data[8:]
        value = 0
        shift = 0
        while True:
            byte, data = data[0], data[1:]
            value |= (byte & 127) << shift
            if byte < 128:
                break
            shift += 7
        if address in records:
            raise SystemExit("Duplicate stack size record")
        records[address] = value
    return records


def main(compiler, plugin, arch="aarch64"):
    rv = arch == "riscv64"
    target = "riscv64gc-unknown-linux-gnu" if rv else "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    marker = "rv64" if rv else "aarch64"
    if f"(rustle-{marker}-sizes-v1)" not in report:
        raise SystemExit(f"Expected the staged {arch} stack size backend")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = f"{arch}-linux-gnu-"
        root = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", root]
    gcc = prefix + "gcc"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=dict(os.environ, LC_ALL="C"),
                                           text=True, timeout=180)

        (work / "frame.rs").write_text(SOURCE)
        (work / "caller.c").write_text(CALLER)
        flags = [*rustc, "--target=" + target, "--edition=2024", "--crate-type=lib", "-Clinker=" + gcc,
                 "-Ccodegen-units=1", "-Cpanic=abort", "-Zfunction-sections=yes", "--emit=obj", "frame.rs"]
        run(*flags, "-Zemit-stack-sizes=no")
        if ".stack_sizes" in run(prefix + "readelf", "-SW", "frame.o"):
            raise SystemExit("Unexpected stack metadata when disabled")
        for level, extra in (("0", []), ("3", ["-Zpatchable-function-entry=7,3"])):
            run(*flags, "-Copt-level=" + level, "-Zemit-stack-sizes", *extra)
            run(gcc, "-fuse-ld=bfd", "-no-pie", "-Wl,--gc-sections", "caller.c", "frame.o", "-o", "probe")
            actual, grown = map(int, run(*runner, "./probe").split())
            if actual < 1552 or grown < 64:
                raise SystemExit(f"Expected large and expanded {arch} frames, got {actual}, {grown}")
            symbols = {fields[-1]: int(fields[0], 16) for line in run(prefix + "nm", "probe").splitlines()
                       if len(fields := line.split()) == 3 and fields[1] in ("T", "t")}
            run(prefix + "objcopy", "--dump-section", ".stack_sizes=sizes", "probe")
            records = decode((work / "sizes").read_bytes())
            if "discarded" in symbols or any(addr not in symbols.values() for addr in records):
                raise SystemExit(f"Orphan {arch} record after section GC")
            for key, expected in (("leaf", 16), ("bigger", actual), ("transfer", grown)):
                size = records.get(symbols[key])
                if size != expected:
                    raise SystemExit(f"Wrong {arch} frame size for {key}: {size}, expected {expected}")
            print(f"{arch} O{level} leaf, large and expanded frames passed (16, {actual}, {grown})")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
