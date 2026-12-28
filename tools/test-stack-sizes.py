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
