"""Call BE8 homogeneous floating-point aggregates across AAPCS64 register boundaries."""
import argparse
import os
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN, arm64_const as arm

tools = Path(__file__).parent
linker = runpy.run_path(str(tools / "gnu_linker.py"))["gnu_linker"]
base = "#![feature(f16)]\n" + runpy.run_path(str(tools / "target-matrix.py"))["SOURCE"].decode() + """
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
impl Copy for f16 {}
impl Copy for f32 {}
impl Copy for f64 {}
"""


def sources():
    common, calls, defs, decls = [base], [], [], []
    expected = bytearray()
    for ty, fmt in [("f16", ">H"), ("f32", ">I"), ("f64", ">Q")]:
        size = struct.calcsize(fmt)
        for n in range(1, 5):
            name = f"H{n}{ty}"
            common.append(f'#[repr(C)] pub struct {name}(' + ', '.join([ty] * n) + ');')
            for count in range(10):
                symbol = f"call_{name}_{count}"
                params = f"_:{ty}, " * count
                signature = f"fn {symbol}({params}a:{name}, tail:{ty}, dst:*mut {ty}) -> {name}"
                decls.append(signature + ";")
                reverse = ", ".join(f"a.{i}" for i in reversed(range(n)))
                defs.append(f'#[unsafe(no_mangle)] pub unsafe extern "C" {signature} {{ *dst = tail; {name}({reverse}) }}')
                args = "1.125, " * count
                # Use typed pointers to preserve signaling NaNs and signed zeros.
                src = 0x60000 + {"f16": 80, "f32": 0, "f64": 40}[ty]
                dst = 0x70000 + len(expected)
                fields = ", ".join(f"*({src + i*8}usize as *const {ty})" for i in range(n))
                tail = f"*({src+32}usize as *const {ty})"
                calls.append(f"let result = {symbol}({args}{name}({fields}), {tail}, {dst}usize as *mut {ty});")
                for i in range(n):
                    calls.append(f"*({dst+8*(i+1)}usize as *mut {ty}) = result.{i};")
                for pos in [4, *reversed(range(n))]:
                    expected += struct.pack(fmt, payload(ty)[pos]).ljust(8, b"\0")
    caller = common + ['unsafe extern "C" {', *decls, '}', '#[unsafe(no_mangle)] pub unsafe extern "C" fn update() {', *calls, '}']
    provider = common + defs
    return "\n".join(caller).encode(), "\n".join(provider).replace("rustle_identity", "provider_identity").encode(), expected


def payload(ty):
    if ty == "f16":
        return [0x7c51, 0x8000, 0x4041, 1, 0xbc01]
    if ty == "f32":
        return [0x7fa12345, 0x80000000, 0x40812345, 1, 0xbf800001]
    return [0x7ff0123456789abc, 0x8000000000000000, 0x408123456789abcd, 1, 0xbff0000000000001]


def execute(image, expected):
    entry, phoff = struct.unpack_from(">QQ", image, 24)
    stride, count = struct.unpack_from(">HH", image, 54)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN)
    cpu.mem_map(0x10000, 0x500000)
    for i in range(count):
        tag, _, start, address, _, length = struct.unpack_from(">IIQQQQ", image, phoff + i * stride)
        if tag == 1 and length:
            cpu.mem_write(address, image[start:start + length])
    cpu.mem_write(0x60000, b"".join(struct.pack(">I", x).ljust(8, b"\0") for x in payload("f32"))
                  + struct.pack(">5Q", *payload("f64"))
                  + b"".join(struct.pack(">H", x).ljust(8, b"\0") for x in payload("f16")))
    cpu.reg_write(arm.UC_ARM64_REG_SP, 0x90000)
    cpu.reg_write(arm.UC_ARM64_REG_LR, 0x50000)
    cpu.emu_start(entry, 0x50000, count=300000)
    assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x50000
    actual = cpu.mem_read(0x70000, len(expected))
    for i in range(0, len(expected), 8):
        assert actual[i:i+8] == expected[i:i+8], (i // 8, actual[i:i+8].hex(), expected[i:i+8].hex())


def main(compiler, plugin, compare):
    caller, provider, expected = sources()
    engines = {"stock": "llvm"} if compare else {}
    engines["candidate"] = str(plugin.resolve(strict=True))
    with tempfile.TemporaryDirectory() as d:
        for os_name in ("linux-gnu", "linux-musl", "netbsd"):
            target = "aarch64_be-unknown-" + os_name
            for level in ("0", "3"):
                for label, backend in engines.items():
                    for unit, source in (("caller", caller), ("provider", provider)):
                        subprocess.run([compiler, "-Zcodegen-backend=" + backend, "--target", target,
                                        "-Cpanic=abort", "--emit=obj", "-Copt-level=" + level, "--crate-type=lib",
                                        "--crate-name", unit, "-o", unit + label + ".o", "-"],
                                       env=dict(os.environ, RUSTC_BOOTSTRAP="1"), input=source, cwd=d,
                                       check=True, timeout=300)
                for a in engines:
                    for b in engines:
                        subprocess.run([linker(target), "-EB", "-static", "-Ttext-segment=0x100000",
                                        "-e", "update", "caller" + a + ".o", "provider" + b + ".o", "-o", "app"],
                                       cwd=d, check=True, timeout=60)
                        execute((Path(d) / "app").read_bytes(), expected)
                        print(target, level, a, b, "120 calls passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--compare", action="store_true", help="also run stock and both mixed directions")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin, args.compare)
