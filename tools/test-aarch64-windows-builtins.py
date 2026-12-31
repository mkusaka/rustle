"""Rebuild Windows ARM64 core and helpers with Cranelift, then execute COFF callers."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


MANIFEST = """
[workspace]
[package]
name = "win_helpers"
version = "0.1.0"
edition = "2024"

[profile.dev]
panic = "abort"
debug = 0
incremental = false
"""

# Cargo's target flags alone would not select the backend for host build
# scripts. Host executables also need a non-LLVM linker on Linux.
WRAPPER = """#!/bin/sh
compiler=$1
shift
for arg in "$@"; do
    case "$arg" in
        --target|--target=*) exec "$compiler" "-Zcodegen-backend=$TEST_PLUGIN" "$@" ;;
    esac
done
exec "$compiler" "-Zcodegen-backend=$TEST_PLUGIN" -Clinker=gcc -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd "$@"
"""


def check_stack(builtins, work):
    import runpy

    from unicorn import UC_ARCH_ARM64, UC_HOOK_MEM_READ, UC_MODE_ARM, Uc
    from unicorn import arm64_const as reg

    runtime = runpy.run_path(str(Path(__file__).with_name("aarch64_coff_runtime.py")))["Runtime"]
    subprocess.run(["ar", "x", builtins], cwd=work, check=True)
    library = runtime(work.glob("*.o"), ["__chkstk"])
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, 0x800000)
    symbols = {}
    library.load(cpu, symbols, [])
    sp, stop = 0xe0000, 0x40000
    touched = []
    cpu.hook_add(UC_HOOK_MEM_READ, lambda cpu, access, addr, size, value, data: touched.append(addr))
    for size in (16, 4096, 4112, 8192, 3*4096+16):
        touched.clear()
        cpu.reg_write(reg.UC_ARM64_REG_X15, size // 16)
        cpu.reg_write(reg.UC_ARM64_REG_X18, 0x1234)
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        cpu.reg_write(reg.UC_ARM64_REG_SP, sp)
        cpu.emu_start(symbols["__chkstk"], stop, count=100)
        assert cpu.reg_read(reg.UC_ARM64_REG_PC) == stop
        assert cpu.reg_read(reg.UC_ARM64_REG_SP) == sp
        assert cpu.reg_read(reg.UC_ARM64_REG_X15) == size // 16
        assert cpu.reg_read(reg.UC_ARM64_REG_X18) == 0x1234
        assert touched == [sp - pos - 4096 for pos in range(0, size, 4096)]
    print("GNU-LLVM __chkstk page probes passed")


def build(compiler, plugin, target, work):
    sysroot = subprocess.check_output(
        [compiler, f"-Zcodegen-backend={plugin}", "--print=sysroot"], text=True).strip()
    library = Path(sysroot) / "lib/rustlib/src/rust/library"
    (work / ".cargo").mkdir()
    shutil.copy(library / ".cargo/config.toml", work / ".cargo")
    (work / "vendor").symlink_to(library / "vendor")
    (work / "Cargo.toml").write_text(MANIFEST)
    (work / "src").mkdir()
    (work / "src/lib.rs").write_text("#![no_std]\n")
    wrapper = work / "rustc-wrapper"
    wrapper.write_text(WRAPPER)
    wrapper.chmod(0o755)
    env = dict(os.environ, RUSTC=str(compiler), RUSTC_BOOTSTRAP="1",
               RUSTC_WRAPPER=str(wrapper), RUSTC_WORKSPACE_WRAPPER="", TEST_PLUGIN=str(plugin),
               CARGO_TARGET_DIR=str(work / "target"), CARGO_ENCODED_RUSTFLAGS="")
    subprocess.run(["cargo", "build", "--offline", "--target", target,
                    "--config", "profile.dev.package.compiler_builtins.opt-level=3",
                    "-Zbuild-std=core,compiler_builtins", "-Zbuild-std-features=compiler-builtins-mem"],
                   cwd=work, env=env, check=True)
    builtins, = (work / "target" / target / "debug").rglob("libcompiler_builtins-*.rlib")
    if target.endswith("gnullvm"):
        check_stack(builtins, work)
    for name in ("test-aarch64-windows-i128.py", "test-aarch64-outline-coff.py"):
        subprocess.run([sys.executable, Path(__file__).with_name(name), compiler, plugin,
                        "--target", target, "--builtins", builtins, "--clif-only"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm"),
                        default="aarch64-pc-windows-msvc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        build(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True),
              args.target, Path(tmp))
