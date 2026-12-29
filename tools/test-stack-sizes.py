"""Verify ELF stack records, GNU as round trips and linker garbage collection."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
source = """
#![no_std]
#[unsafe(no_mangle)]
pub fn leaf(x: u64) -> u64 { x }
unsafe extern "C" { fn consume(x: *mut u8); }
#[unsafe(no_mangle)]
pub fn bigger() {
    let mut x = core::mem::MaybeUninit::<[u8; 320]>::uninit();
    unsafe { consume(x.as_mut_ptr().cast()); }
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


with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, text=True, check=True,
                              stdout=subprocess.PIPE, timeout=120).stdout

    Path(tmp, "frame.rs").write_text(source)
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "-Ccodegen-units=1", "-Copt-level=" + level, "-Zfunction-sections=yes",
            "-Zemit-stack-sizes", "--emit=obj,asm", "frame.rs")
        run("as", "frame.s", "-o", "assembled.o")
        for obj in ("frame.o", "assembled.o"):
            for root in ("leaf", "bigger"):
                run("ld.bfd", "--gc-sections", "--defsym=consume=0x400000", "--defsym=memcpy=0x400010",
                    "-e", root, obj, "-o", "linked")
                Path(tmp, "sizes").unlink(missing_ok=True)
                run("objcopy", "--dump-section", ".stack_sizes=sizes", "linked")
                records = decode(Path(tmp, "sizes").read_bytes())
                asm = run("objdump", "-d", "--disassemble=" + root, "linked")
                address = int(re.search(r"([0-9a-f]+) <" + root + ">:", asm)[1], 16)
                sub = re.search(r"sub\s+\$0x([0-9a-f]+),%rsp", asm)
                expected = 8 + (int(sub[1], 16) if sub else 0)
                if records.get(address) != expected or (root == "leaf" and len(records) != 1):
                    raise SystemExit(f"Incorrect stack size metadata for {root} in {obj}")

    # The frontend accepts huge arrays. Check the physical stack probe and
    # the public main shim without attempting a multi-terabyte allocation.
    Path(tmp, "huge.rs").write_text("""
#[inline(never)]
fn large() -> [u8; 1usize << 42] { unimplemented!() }
fn main() { large(); }
""")
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Copt-level=" + level,
            "-Ccodegen-units=1", "--emit=obj", "huge.rs")
        symbols = run("nm", "--defined-only", "huge.o")
        if not re.search(r" T main$", symbols, re.M) or "__rustle_stack_" not in symbols:
            raise SystemExit("Missing large frame or public main shim")
        asm = run("objdump", "-d", "huge.o")
        if not re.search(r"movabs\s+\$0x40000000000,%rax", asm) or "-0x1000(%rsp)" not in asm:
            raise SystemExit("Missing large stack size or page probe")

    # Test both directions with an argument small enough for a normal stack.
    Path(tmp, "byval.rs").write_text("""
#![no_std]
#[repr(C, align(4096))]
pub struct Page(pub u64, pub [u64; 510], pub u64);
unsafe extern "C" {
    fn from_rust(value: Page);
    fn check(first: u64, last: u64, address: usize);
}
#[unsafe(no_mangle)]
pub extern "C" fn from_c(value: Page) {
    unsafe { check(value.0, value.2, &value as *const _ as usize) };
}
#[unsafe(no_mangle)]
pub extern "C" fn send() {
    let page = Page(41, [0; 510], 43);
    unsafe { from_rust(page) };
}
""")
    Path(tmp, "caller.c").write_text("""
#include <stdint.h>
#include <stdlib.h>
typedef struct __attribute__((aligned(4096))) { uint64_t x[512]; } Page;
extern void from_c(Page value);
extern void send(void);
static int calls;
void check(uint64_t first, uint64_t last, uintptr_t address) {
    if (first != 41 || last != 43 || address % 4096) abort();
    ++calls;
}
void from_rust(Page p) { check(p.x[0], p.x[511], (uintptr_t)&p); }
int main(void) {
    Page p = { .x = { [0] = 41, [511] = 43 } };
    from_c(p);
    send();
    return calls != 2;
}
""")
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "-Cpanic=abort", "-Copt-level=" + level, "--emit=obj", "byval.rs")
        run("gcc", "-fuse-ld=bfd", "-Wno-psabi", "caller.c", "byval.o", "-o", "caller")
        run("./caller")
