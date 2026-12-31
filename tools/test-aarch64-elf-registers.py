"""Exercise ELF AAPCS64 bfloat16 and Rust SIMD registers and stack slots."""
from io import BytesIO
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, arm64_const as arm

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
SOFT_SIMD = b"#![feature(repr_simd)]\n" + BASE + b"""
#[repr(simd)] pub struct Pair([u8; 2]);
#[unsafe(no_mangle)] pub extern "C" fn pass(v: Pair) -> Pair { v }
"""
SOURCE = BASE + b"""
#[lang = "f16b"]
#[repr(transparent)]
pub struct BFloat(u16);

#[repr(C)]
pub struct Triple(BFloat, BFloat, BFloat);

#[unsafe(no_mangle)]
pub extern "C" fn bf_pack(bits: u16) -> BFloat { BFloat(bits) }

#[unsafe(no_mangle)]
pub extern "C" fn bf_unpack(x: BFloat) -> u16 { x.0 }

#[unsafe(no_mangle)]
pub extern "C" fn bf_rotate(v: Triple) -> Triple { Triple(v.1, v.2, v.0) }

#[unsafe(no_mangle)]
pub extern "C" fn bf_ninth(
    _: BFloat, _: BFloat, _: BFloat, _: BFloat,
    _: BFloat, _: BFloat, _: BFloat, _: BFloat, x: BFloat,
) -> BFloat { x }
"""


SIMD = b"#![feature(repr_simd, intrinsics)]\n" + SOURCE + b"""
#[lang = "freeze"] pub unsafe trait Freeze {}
#[lang = "destruct"] pub trait Destruct {}
#[rustc_intrinsic] pub const unsafe fn transmute<Src, Dst>(src: Src) -> Dst;
"""
SHAPES = [(1, 8), (1, 16), (1, 32), (1, 64), (2, 8), (2, 16), (4, 8)]
TYPES = [(f"{sign}{bits}", lanes, bits) for sign in "ui" for lanes, bits in SHAPES]
TYPES.append(("*const u32", 1, 64))
for i, (element, lanes, bits) in enumerate(TYPES):
    word = element if element.startswith("*") else f"u{lanes * bits}"
    SIMD += f"""
#[repr(simd)] pub struct Vec{i}([{element}; {lanes}]);
#[unsafe(no_mangle)] pub fn lane_pack_{i}(bits: {word}) -> Vec{i} {{ unsafe {{ transmute(bits) }} }}
#[unsafe(no_mangle)] pub fn lane_read_{i}(v: Vec{i}) -> {word} {{ unsafe {{ transmute(v) }} }}
#[unsafe(no_mangle)] pub fn lane_ninth_{i}(
    _: Vec{i}, _: Vec{i}, _: Vec{i}, _: Vec{i}, _: Vec{i}, _: Vec{i}, _: Vec{i}, _: Vec{i}, v: Vec{i},
) -> Vec{i} {{ v }}
""".encode()


def functions(path):
    obj = ELFFile(BytesIO(path.read_bytes()))
    relocated = {s["sh_info"] for s in obj.iter_sections()
                 if s["sh_type"] in ("SHT_REL", "SHT_RELA") and s.num_relocations()}
    code = {}
    for symbol in obj.get_section_by_name(".symtab").iter_symbols():
        if symbol.name.startswith(("bf_", "lane_")):
            index = symbol["st_shndx"]
            if index in relocated:
                raise AssertionError("unresolved reference in " + symbol.name)
            start = symbol["st_value"]
            code[symbol.name] = obj.get_section(index).data()[start:start + symbol["st_size"]]
    return code


def machine(body, cpu_model, shadow=False):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    if cpu_model is not None:
        cpu.ctl_set_cpu_model(cpu_model)
    cpu.mem_map(0x10000, 0x30000)
    cpu.mem_write(0x10000, body)
    if shadow:
        cpu.reg_write(arm.UC_ARM64_REG_X18, 0x25000)
    return cpu


def check(code, cpu_model=None, *, shadow=False):
    h = arm.UC_ARM64_REG_H0
    w = arm.UC_ARM64_REG_W0
    for name in ("bf_pack", "bf_unpack", "bf_rotate", "bf_ninth"):
        cpu = machine(code[name], cpu_model, shadow)
        for x in (0, 1, 0x7f, 0x8000, 0x3f80, 0x7f80, 0xff80, 0x7f81, 0xffc1, 0xffff):
            y, z = x ^ 0x5555, x ^ 0xaaaa
            cpu.reg_write(arm.UC_ARM64_REG_SP, 0x30000)
            cpu.reg_write(arm.UC_ARM64_REG_LR, 0x20000)
            cpu.reg_write(w, x if name == "bf_pack" else y)
            cpu.reg_write(h, x if name in ("bf_unpack", "bf_rotate") else y)
            cpu.reg_write(h + 1, y)
            cpu.reg_write(h + 2, z)
            cpu.mem_write(0x30000, x.to_bytes(2, "little") + b"\xa5" * 6)
            cpu.emu_start(0x10000, 0x20000, count=256)
            if shadow:
                assert cpu.reg_read(arm.UC_ARM64_REG_X18) == 0x25000
            assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x20000
            assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x30000
            if name == "bf_rotate":
                assert [cpu.reg_read(h+i) for i in range(3)] == [y, z, x]
            else:
                result = w if name == "bf_unpack" else h
                assert cpu.reg_read(result) & 0xffff == x, (name, hex(x))


def check_simd(code, cpu_model=None, *, shadow=False):
    x = arm.UC_ARM64_REG_X0
    d = arm.UC_ARM64_REG_D0
    for i, (_, lanes, bits) in enumerate(TYPES):
        mask = (1 << (lanes * bits)) - 1
        unit = (1 << bits) - 1
        # LLVM widens each narrow integer lane separately. Fill unused bits
        # on entry, but compare only the bits specified by the ABI on return.
        wide = 64 // lanes
        used = sum(unit << (j * wide) for j in range(lanes))
        for op in ("pack", "read", "ninth"):
            name = f"lane_{op}_{i}"
            cpu = machine(code[name], cpu_model, shadow)
            for payload in (0x0183456789abcdef, 0, 0xfedcba9876543210):
                value = payload & mask
                widened = sum(((value >> (j * bits)) & unit) << (j * wide) for j in range(lanes))
                poisoned = widened | ((1 << 64) - 1 - used)
                cpu.reg_write(arm.UC_ARM64_REG_SP, 0x30000)
                cpu.reg_write(arm.UC_ARM64_REG_LR, 0x20000)
                cpu.reg_write(x, value if op == "pack" else value ^ mask)
                cpu.reg_write(d, poisoned if op == "read" else widened ^ used)
                cpu.mem_write(0x30000, poisoned.to_bytes(8, "little"))
                cpu.emu_start(0x10000, 0x20000, count=256)
                if shadow:
                    assert cpu.reg_read(arm.UC_ARM64_REG_X18) == 0x25000
                assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x20000
                assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x30000
                actual = cpu.reg_read(x) & mask if op == "read" else cpu.reg_read(d) & used
                expected = value if op == "read" else widened
                assert actual == expected, (name, hex(actual), hex(expected))


def main(compiler, plugin):
    soft = "aarch64-unknown-none-softfloat"
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=120)
        targets = (
            "aarch64-unknown-none", "aarch64-linux-android",
            "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl",
            "aarch64-unknown-linux-ohos", "aarch64-unknown-freebsd",
            "aarch64-unknown-netbsd", "aarch64-unknown-openbsd", "aarch64-unknown-fuchsia",
            "aarch64-kmc-solid_asp3", "aarch64-nintendo-switch-freestanding",
            "aarch64-oe-linux-gnu", "aarch64-unknown-helenos",
            "aarch64-unknown-illumos", "aarch64-unknown-l4re-uclibc",
            "aarch64-unknown-managarm-mlibc", "aarch64-unknown-nto-qnx700",
            "aarch64-unknown-nto-qnx710", "aarch64-unknown-nto-qnx710_iosock",
            "aarch64-unknown-qnx", "aarch64-unknown-redox",
            "aarch64-unknown-trusty", "aarch64-wrs-vxworks",
            "aarch64-unknown-hermit", "aarch64-unknown-hyperlight",
            "aarch64-unknown-linux-pauthtest", "aarch64-unknown-nuttx",
            "aarch64-unknown-qtee", "aarch64-unknown-teeos", "aarch64v8r-unknown-none",
        )
        for hard in targets:
            for backend in ("llvm", plugin):
                cmd = [compiler, f"-Zcodegen-backend={backend}", "--crate-type=lib", "-Cpanic=abort",
                       "--edition=2024", "--target", hard]
                cfg = subprocess.check_output([*cmd, "--print=cfg"], **opts)
                assert b"target_has_reliable_f16b" in cfg.splitlines()
                for level in (0, 3):
                    subprocess.run([*cmd, f"-Copt-level={level}", "--emit=obj=bf.o", "-"],
                                   input=SIMD, check=True, **opts)
                    code = functions(Path(tmp, "bf.o"))
                    shadow = hard == "aarch64-unknown-fuchsia"
                    # The authenticated B-key return instruction requires
                    # a CPU model with pointer authentication enabled.
                    model = arm.UC_CPU_ARM64_MAX if hard == "aarch64-unknown-linux-pauthtest" else None
                    check(code, model, shadow=shadow)
                    check_simd(code, model, shadow=shadow)
                    label = backend.name if isinstance(backend, Path) else backend
                    print(f"{hard} {label} O{level}: bfloat16 and {len(TYPES)} SIMD types passed")
        cmd = [compiler, f"-Zcodegen-backend={plugin}", "--target", soft, "--crate-type=lib",
               "--edition=2024", "-Cpanic=abort", "--emit=obj=soft.o", "-"]
        diagnostic = b"requires the `neon` target feature"
        result = subprocess.run(cmd, input=SOFT_SIMD, capture_output=True, **opts)
        if (result.returncode != 1 or Path(tmp, "soft.o").exists()
                or diagnostic not in result.stderr or b"internal compiler error" in result.stderr
                or b"panicked at" in result.stderr):
            raise SystemExit(f"expected {diagnostic!r} on {soft}, got {result.stderr!r}")
        for level in (0, 3):
            subprocess.run([*cmd[:-1], f"-Copt-level={level}", "-"], input=SOURCE, check=True, **opts)
            code = functions(Path(tmp, "soft.o"))
            for name in ("bf_pack", "bf_unpack", "bf_rotate", "bf_ninth"):
                cpu = machine(code[name], None)
                for x in (0, 1, 0x8000, 0x3f80, 0x7f80, 0x7f81, 0xffc1, 0xffff):
                    arg = x | (0xcafe7f80 << 16) if name == "bf_rotate" else x
                    cpu.reg_write(arm.UC_ARM64_REG_SP, 0x30000)
                    cpu.reg_write(arm.UC_ARM64_REG_LR, 0x20000)
                    cpu.reg_write(arm.UC_ARM64_REG_X0, arg ^ 1 if name == "bf_ninth" else arg)
                    cpu.reg_write(arm.UC_ARM64_REG_H0, x ^ 0xffff)
                    cpu.mem_write(0x30000, x.to_bytes(2, "little") + b"\xa5" * 6)
                    cpu.emu_start(0x10000, 0x20000, count=256)
                    assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x20000
                    assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x30000
                    bits = 48 if name == "bf_rotate" else 16
                    expected = (x << 32) | 0xcafe7f80 if name == "bf_rotate" else x
                    actual = cpu.reg_read(arm.UC_ARM64_REG_X0) & ((1 << bits) - 1)
                    assert actual == expected, (name, hex(actual), hex(expected))
            print(f"{soft} O{level}: integer-register bfloat16 passed, C SIMD without NEON rejected")


if __name__ == "__main__":
    main(*(Path(a).resolve(strict=True) for a in sys.argv[1:]))
