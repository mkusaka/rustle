"""Check bfloat16 and narrow Rust SIMD argument slots in Mach-O and COFF."""
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import arm64_const as arm

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
registers = runpy.run_path(str(Path(__file__).with_name("test-aarch64-elf-registers.py")))


FLOATS = (("f16", 1), ("f16", 2), ("f32", 1))


def fixture():
    source = b"#![feature(f16, simd_ffi)]\n" + registers["SIMD"]
    # Use the mixed-bank helper's read_* symbol convention on both formats.
    source = source.replace(b"fn bf_", b"fn read_bf_").replace(b"fn lane_", b"fn read_lane_")
    types = ["BFloat"] + [f"Vec{i}" for i in range(len(registers["TYPES"]))]
    for name in types:
        abi = 'extern "C"' if name == "BFloat" else ""
        args = ", ".join([f"_: {name}"] * 10)
        source += f"""
#[unsafe(no_mangle)]
pub {abi} fn read_spill_{name}({args}, last: {name}) -> {name} {{ last }}
""".encode()
    for ty, n in FLOATS:
        name = f"V{ty}x{n}"
        source += f"#[repr(simd)] pub struct {name}([{ty}; {n}]);\n".encode()
        args = ", ".join([f"_: {name}"] * 10)
        for label, abi in (("rust", ""), ("c", 'extern "C"')):
            source += f"""
#[unsafe(no_mangle)]
pub {abi} fn read_spill_{label}_{name}({args}, last: {name}) -> {name} {{ last }}
""".encode()
    return source


def check_spills(code, target, model):
    # Darwin packs consecutive bfloat16 arguments on the stack. Windows
    # allocates eight bytes each. Widened SIMD vectors always use eight.
    slot = 2 if target.startswith("aarch64-apple-") else 8
    masks = {"BFloat": (slot, 0xffff)}
    for i, (_, lanes, bits) in enumerate(registers["TYPES"]):
        mask = sum(((1 << bits) - 1) << (j * (64 // lanes)) for j in range(lanes))
        masks[f"Vec{i}"] = (8, mask)
    # A one-lane f16 spills like a scalar half. With two half lanes
    # or one f32 lane Darwin reserves a full eight-byte stack slot.
    for ty, n in FLOATS:
        width = int(ty[1:]) * n
        for label in ("rust", "c"):
            masks[f"{label}_V{ty}x{n}"] = (slot if width == 16 else 8, (1 << width) - 1)
    for name, (stride, mask) in masks.items():
        cpu = registers["machine"](code[f"spill_{name}"], model)
        data = bytes(range(1, 33))
        cpu.mem_write(0x30000, data)
        cpu.reg_write(arm.UC_ARM64_REG_SP, 0x30000)
        cpu.reg_write(arm.UC_ARM64_REG_LR, 0x20000)
        cpu.emu_start(0x10000, 0x20000, count=256)
        assert cpu.reg_read(arm.UC_ARM64_REG_PC) == 0x20000
        assert cpu.reg_read(arm.UC_ARM64_REG_SP) == 0x30000
        actual = cpu.reg_read(arm.UC_ARM64_REG_D0) & mask
        expected = int.from_bytes(data[2 * stride:3 * stride], "little") & mask
        assert actual == expected, (target, name, hex(expected), hex(actual))


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    source = fixture()
    targets = (
        "aarch64-apple-darwin", "aarch64-apple-ios", "aarch64-apple-ios-sim",
        "aarch64-apple-ios-macabi", "aarch64-apple-tvos", "aarch64-apple-tvos-sim",
        "aarch64-apple-visionos", "aarch64-apple-visionos-sim",
        "aarch64-apple-watchos", "aarch64-apple-watchos-sim",
        "aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm", "aarch64-uwp-windows-msvc",
    )
    for target in targets:
        for backend in ("llvm", plugin):
            cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                           "--print=cfg"], text=True, timeout=60)
            assert "target_has_reliable_f16b" in cfg.splitlines()
            for level in (0, 3):
                bodies = mixed["compile_code"](compiler, objdump, target, backend, source,
                                               f"-Copt-level={level}", "--edition=2024")
                code = {key.removeprefix("read_"): bytes(value) for key, value in bodies.items()}
                # Apple M1 code can use half-precision FMOV for a narrow vector.
                model = arm.UC_CPU_ARM64_MAX if target.startswith("aarch64-apple-") else None
                registers["check"](code, model)
                registers["check_simd"](code, model)
                check_spills(code, target, model)
                print(f"{target} {Path(backend).name} O{level}: bfloat16 and SIMD registers and spills passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))
