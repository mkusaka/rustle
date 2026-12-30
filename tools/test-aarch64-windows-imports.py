"""Link Rust COFF archives in both directions and inspect the PE import cells."""
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

PRODUCER = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
#[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
"""
CONSUMER = b"""
#![feature(no_core)]
#![no_core]
extern crate producer;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut producer::SAVED }
"""


def read_u64(image, address):
    pe, = struct.unpack_from("<I", image, 0x3c)
    count, = struct.unpack_from("<H", image, pe + 6)
    optional, = struct.unpack_from("<H", image, pe + 20)
    base, = struct.unpack_from("<Q", image, pe + 48)
    for i in range(count):
        at = pe + 24 + optional + 40 * i
        size, rva, raw, offset = struct.unpack_from("<IIII", image, at + 8)
        delta = address - base - rva
        if 0 <= delta <= min(raw, size) - 8:
            return struct.unpack_from("<Q", image, offset + delta)[0]
    raise AssertionError("Missing initialized data for imported address")


def main(compiler, backend):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    for target in ("x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc",
                   "x86_64-pc-windows-gnu", "x86_64-pc-cygwin"):
        cmd = [compiler, "-Zthreads=1", "-Ccodegen-units=1", "--target", target,
               "--crate-type=rlib", "-Cpanic=abort", "-Awarnings"]
        for provider, consumer in dict.fromkeys(((backend, "llvm"), ("llvm", backend), (backend, backend))):
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run([*cmd, "-Zcodegen-backend=" + provider, "--crate-name=producer",
                                "-o", "libproducer.rlib", "-"],
                               input=PRODUCER, cwd=tmp, check=True, timeout=90)
                subprocess.run([*cmd, "-Zcodegen-backend=" + consumer, "--crate-name=consumer",
                                "--extern", "producer=libproducer.rlib", "--emit=obj", "-o", "c.obj", "-"],
                               input=CONSUMER, cwd=tmp, check=True, timeout=90)
                assert b"__imp_SAVED\0" in Path(tmp, "c.obj").read_bytes(), target
                subprocess.run([lld, "-flavor", "link", "-dll", "-noentry", "-nodefaultlib",
                                "-export:address", "-out:probe.dll", "-map:probe.map", "c.obj", "libproducer.rlib"],
                               cwd=tmp, check=True, timeout=60)
                symbols = Path(tmp, "probe.map").read_text()
                addresses = dict(re.findall(r"^ \w+:\w+\s+((?:__imp_)?SAVED)\s+([0-9a-fA-F]+)\s", symbols, re.M))
                dll = Path(tmp, "probe.dll").read_bytes()
                value = read_u64(dll, int(addresses["__imp_SAVED"], 16))
                assert value == int(addresses["SAVED"], 16) and read_u64(dll, value) == 7, target
        print(f"{target} resolved Rust rlib data imports")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if plugin == "--llvm-control" else str(Path(plugin).resolve(strict=True)))
