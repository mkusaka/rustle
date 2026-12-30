"""Exercise native thread-local variable descriptors in linked Mach-O dylibs."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_ARCH_X86, UC_MODE_ARM, UC_MODE_64
from unicorn import arm64_const as a64, x86_const as x64

BASE = b"#![feature(thread_local)]\n" + runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
"""
CLIENT = BASE + b"""
#[thread_local] #[unsafe(link_section="__DATA,__thread_data")] static mut A: u64 = 7;
#[thread_local] #[unsafe(link_section="__DATA,__thread_bss")] static mut B: u64 = 0;
unsafe extern "C" { #[thread_local] static mut FOREIGN: u64; }
#[unsafe(no_mangle)] pub extern "C" fn addr_a() -> *mut u64 { &raw mut A }
#[unsafe(no_mangle)] pub extern "C" fn addr_b() -> *mut u64 { &raw mut B }
#[unsafe(no_mangle)] pub extern "C" fn imported() -> *mut u64 { &raw mut FOREIGN }
"""
PROVIDER = BASE.replace(b"rustle_identity", b"provider_identity") + b"""
extern "C" fn init() -> u64 { 11 }
extern "C" fn term() -> u64 { 22 }
extern "C" fn tls_init() -> u64 { 33 }
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__mod_init_func")]
pub static mut INIT: extern "C" fn() -> u64 = init;
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__mod_term_func")]
pub static mut TERM: extern "C" fn() -> u64 = term;
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__thread_init")]
pub static mut TLS_INIT: extern "C" fn() -> u64 = tls_init;
#[thread_local] #[unsafe(no_mangle)] pub static mut FOREIGN: u64 = 9;
#[unsafe(no_mangle)] pub extern "C" fn _tlv_bootstrap(ptr: *mut u64) -> *mut u64 { ptr }
"""


def run(obj, arm):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM) if arm else Uc(UC_ARCH_X86, UC_MODE_64)
    slide, stop, stack = 0x10000, 0x60000, 0x70000
    cpu.mem_map(slide, 0x100000)
    symbols, tls, hooks = {}, {}, {}
    count, = struct.unpack_from("<I", obj, 16)
    pos = 32
    for _ in range(count):
        kind, size = struct.unpack_from("<II", obj, pos)
        if kind == 0x19:
            address, length, fileoff, filesize = struct.unpack_from("<QQQQ", obj, pos + 24)
            if filesize:
                cpu.mem_write(slide + address, obj[fileoff:fileoff + filesize])
            sections, = struct.unpack_from("<I", obj, pos + 64)
            for index in range(sections):
                at = pos + 72 + index * 80
                addr, length = struct.unpack_from("<QQ", obj, at + 32)
                flags, = struct.unpack_from("<I", obj, at + 64)
                if (flags & 255) in (17, 18, 19):
                    tls[flags & 255] = addr, length
                elif (flags & 255) in (9, 10, 21):
                    assert length == 8
                    hooks[flags & 255], = struct.unpack("<Q", cpu.mem_read(slide + addr, 8))
        elif kind == 2:
            table, nsyms, strings = struct.unpack_from("<III", obj, pos + 8)
            for i in range(nsyms):
                offset, _, _, _, value = struct.unpack_from("<IBBHQ", obj, table + i * 16)
                name = obj[strings + offset:].split(b"\0", 1)[0]
                symbols[name] = value
        pos += size

    start, initialized = tls[17]
    bss, zeros = tls[18]
    table, size = tls[19]
    assert initialized == 16 and zeros == 8 and bss == start + initialized and size == 72
    # lld stores the non-preemptible local resolver relative to the TLS
    # template. Model dyld's installation of a callable descriptor thunk.
    offsets = {}
    for desc in range(table, table + size, 24):
        relative, key, offset = struct.unpack("<qQQ", cpu.mem_read(slide + desc, 24))
        assert relative + start == symbols[b"__tlv_bootstrap"] and key == 0
        cpu.mem_write(slide + desc, struct.pack("<Q", slide + symbols[b"__tlv_bootstrap"]))
        offsets[slide + desc] = offset
    assert set(offsets.values()) == {0, 8, 16}

    sp, pc, result = ((a64.UC_ARM64_REG_SP, a64.UC_ARM64_REG_PC, a64.UC_ARM64_REG_X0)
                      if arm else (x64.UC_X86_REG_RSP, x64.UC_X86_REG_RIP, x64.UC_X86_REG_RAX))

    def invoke(address):
        cpu.reg_write(sp, stack if arm else stack - 8)
        if arm:
            cpu.reg_write(a64.UC_ARM64_REG_LR, stop)
        else:
            cpu.mem_write(stack - 8, struct.pack("<Q", stop))
        cpu.emu_start(slide + address, stop, count=200)
        assert cpu.reg_read(pc) == stop and cpu.reg_read(sp) == stack
        return cpu.reg_read(result)

    # Rebase each constructor, terminator and per-thread initializer
    # pointer and check the function selected by the loader's section type.
    for kind, expected in ((9, 11), (10, 22), (21, 33)):
        assert invoke(hooks[kind]) == expected

    # The identity resolver returns the descriptor passed by each caller.
    for func, initial in ((b"_addr_a", 7), (b"_addr_b", 0), (b"_imported", 9)):
        desc = invoke(symbols[func])
        assert cpu.mem_read(slide + start + offsets[desc], 8) == struct.pack("<Q", initial)
        if func == b"_imported":
            assert desc == slide + symbols[b"_FOREIGN"]


def main(compiler, plugin, provider):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    with tempfile.TemporaryDirectory() as tmp:
        for arch, cpu in (("aarch64", "arm64"), ("x86_64", "x86_64")):
            target = arch + "-apple-darwin"
            for name, source in (("client", CLIENT), ("provider", PROVIDER)):
                subprocess.run([compiler, "--target", target, "-Zcodegen-backend=" + (provider if name == "provider" else plugin),
                                "--crate-name", name, "-Cpanic=abort", "-Zthreads=1", "-Ccodegen-units=1",
                                "--crate-type=lib", "-O", "-Awarnings", "--emit=obj", "-o", name + ".o", "-"],
                               input=source, cwd=tmp, check=True, timeout=90)
            subprocess.run([lld, "-flavor", "darwin", "-arch", cpu, "-platform_version", "macos", "13.0", "13.0",
                            "-dylib", "-no_fixup_chains", "-o", "libprobe.dylib", "client.o", "provider.o"],
                           cwd=tmp, check=True, timeout=30)
            run(Path(tmp, "libprobe.dylib").read_bytes(), cpu == "arm64")
            print(f"{target} native TLV descriptors")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("backend", nargs="?")
    parser.add_argument("--llvm-control", action="store_true")
    parser.add_argument("--mix", action="store_true", help="also exercise both compiler directions")
    args = parser.parse_args()
    if bool(args.backend) == args.llvm_control or (args.mix and args.llvm_control):
        parser.error("supply either a backend path or --llvm-control")
    compiler = str(args.compiler.resolve(strict=True))
    plugin = "llvm" if args.llvm_control else str(Path(args.backend).resolve(strict=True))
    main(compiler, plugin, plugin)
    if args.mix:
        main(compiler, "llvm", plugin)
        main(compiler, plugin, "llvm")
