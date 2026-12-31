"""Build core and compiler-builtins with Rustle and call their AArch64 runtime."""
import argparse
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile


GNU = "aarch64-unknown-linux-gnu"
FUCHSIA = "aarch64-unknown-fuchsia"
ENTRY = """
.text
.globl _start
_start:
    ldr x0,[sp]
    sub x0,x0,#1
    bl verify
    mov x8,#93
    svc #0
"""
FUCHSIA_ENTRY = """
.text
.globl _start
_start:
    ldr x0,[sp]
    sub x0,x0,#1
    adrp x18,shadow
    add x18,x18,:lo12:shadow
    bl verify
    adrp x1,shadow
    add x1,x1,:lo12:shadow
    cmp x18,x1
    b.eq 1f
    mov x0,#1
1:  mov x8,#93
    svc #0
.bss
.balign 16
shadow:
    .skip 65536
"""
MANIFEST = """
[workspace]
[package]
name = "outlined_runtime"
version = "0.1.0"
edition = "2024"

[lib]
crate-type = ["staticlib"]

[profile.dev]
panic = "abort"
incremental = false
debug = 0
"""
RUNTIME = """
#[panic_handler]
fn abort(_: &core::panic::PanicInfo) -> ! { loop {} }
#[unsafe(no_mangle)]
pub extern "C" fn verify(lse: u64) -> u64 {
    let mut value = 0;
    unsafe {
        if lse != 0 { __rust_enable_lse(); }
        exercise(&mut value);
    }
    0
}
"""


def main(compiler, plugin, target, directory):
    compiler_root = Path(subprocess.check_output(
        [compiler, f"-Zcodegen-backend={plugin}", "--print=sysroot"], text=True).strip())
    library = compiler_root / "lib/rustlib/src/rust/library"
    (directory / ".cargo").mkdir()
    shutil.copy(library / ".cargo/config.toml", directory / ".cargo")
    (directory / "vendor").symlink_to(library / "vendor")
    (directory / "Cargo.toml").write_text(MANIFEST)
    (directory / "start.S").write_text(FUCHSIA_ENTRY if target == FUCHSIA else ENTRY)
    (directory / "src").mkdir()
    fixture = runpy.run_path(str(Path(__file__).with_name("test-aarch64-outline.py")))
    source = fixture["probe"]().partition("fn main()")[0]
    (directory / "src/lib.rs").write_text("#![no_std]\n" + source + RUNTIME)
    env = dict(os.environ, RUSTC=str(compiler), RUSTC_BOOTSTRAP="1",
               CARGO_TARGET_DIR=str(directory / "target"),
               CARGO_ENCODED_RUSTFLAGS=f"-Zcodegen-backend={plugin}")
    subprocess.run(["cargo", "build", "--offline", "--target", target,
                    "-Zbuild-std=core,compiler_builtins", "-Zbuild-std-features=compiler-builtins-mem"],
                   cwd=directory, env=env, check=True)
    archive = directory / "target" / target / "debug/liboutlined_runtime.a"
    listing = subprocess.check_output(["aarch64-linux-gnu-nm", "-A", "--defined-only", archive],
                                      text=True, stderr=subprocess.PIPE)
    helpers = [line.split()[-1] for line in listing.splitlines()
               if ":compiler_builtins-" in line and line.split()[-1].startswith("__aarch64_")]
    expected = {f"__aarch64_{op}{size}_{order}"
                for op in ("cas", "swp", "ldadd", "ldclr", "ldset", "ldeor")
                for size in (1, 2, 4, 8, 16) if size < 16 or op == "cas"
                for order in ("relax", "acq", "rel", "acq_rel")}
    missing = expected.difference(helpers)
    if missing:
        raise AssertionError(f"Missing rebuilt helpers: {sorted(missing)}")
    subprocess.run(["aarch64-linux-gnu-as", "start.S", "-o", "start.o"],
                   cwd=directory, check=True)
    # No driver, libc or libgcc. Recursive helper calls cannot complete
    # the full exercise on either the baseline or the LSE implementation.
    subprocess.run(["aarch64-linux-gnu-ld", "-static", "--gc-sections", "-e", "_start",
                    "start.o", archive, "-o", "verify"], cwd=directory, check=True)
    if subprocess.check_output(["aarch64-linux-gnu-nm", "-u", "verify"], cwd=directory):
        raise AssertionError("unresolved references in the static AArch64 probe")
    for cpu, args in (("cortex-a53", []), ("max", ["lse"])):
        subprocess.run(["qemu-aarch64", "-cpu", cpu, "./verify", *args],
                       cwd=directory, check=True, timeout=60)
    print(f"{target}: {len(expected)} rebuilt AArch64 atomic helpers passed both CPU paths")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=(GNU, FUCHSIA), default=GNU)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target, Path(tmp))
