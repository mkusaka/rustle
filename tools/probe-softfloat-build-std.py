"""Build core, compiler-builtins and a no_std program with the selected backend."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TARGETS = {
    "aarch64-unknown-none-softfloat": (
        "aarch64", [], "bl run_probe; mov x8, #93; svc #0", []),
    "riscv64imac-unknown-none-elf": (
        "riscv64", ["-march=rv64imac", "-mabi=lp64"], "call run_probe; li a7, 93; ecall",
        ["-cpu", "sifive-e51"]),
}

MANIFEST = """
[package]
name = "soft_probe"
version = "0.0.0"
edition = "2024"

[lib]
crate-type = ["staticlib"]

[workspace]

[profile.dev]
debug = false
panic = "abort"
opt-level = 2
codegen-units = 8
"""

SOURCE = """
#![no_std]
#![feature(f16, f128, core_intrinsics)]
#![allow(internal_features)]
use core::hint::black_box;

#[panic_handler]
fn halt(_: &core::panic::PanicInfo<'_>) -> ! {
    loop { core::hint::spin_loop() }
}

#[unsafe(no_mangle)]
pub extern "C" fn run_probe() -> usize {
    let x = black_box(9u64) as f64;
    let y = black_box(1.5f32) as f64;
    let difference = x * y - x / y;
    let ok = (difference + 0.5) == 8.0 && difference < x && difference as u64 == 7
        && (black_box(f64::NAN) as i32) == 0
        && (black_box(f32::INFINITY) as i8) == i8::MAX
        && black_box(-0.5f32).abs() == 0.5
        && core::intrinsics::sqrt(black_box(2.25f16)) == 1.5
        && core::intrinsics::fma(black_box(2.0f128), 3.0, -1.0) == 5.0;
    usize::from(!ok)
}
"""

# Cargo normally builds host-side build scripts with the default compiler
# backend. Route those through the same plugin and the system GNU linker.
WRAPPER = """#!/usr/bin/env python3
import os, sys
compiler, *args = sys.argv[1:]
flags = ["-Zcodegen-backend=" + os.environ["PROBE_PLUGIN"]]
if "--target" not in args:
    flags += ["-Zunstable-options", "-Clinker=gcc", "-Clinker-features=-lld",
              "-Clink-arg=-fuse-ld=bfd"]
elif "--crate-name" in args:
    with open(os.environ["PROBE_TRACE"], "a") as trace:
        print(args[args.index("--crate-name") + 1], file=trace)
os.execv(compiler, [compiler, *flags, *args])
"""


def check(compiler, plugin, target):
    arch, as_args, entry, cpu = TARGETS[target]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "src").mkdir()
        (work / "src/lib.rs").write_text(SOURCE)
        (work / "Cargo.toml").write_text(MANIFEST)
        vendor = compiler.parent.parent / "lib/rustlib/src/rust/library/vendor"
        if vendor.is_dir():
            (work / "vendor").symlink_to(vendor, target_is_directory=True)
            (work / ".cargo").mkdir()
            (work / ".cargo/config.toml").write_text(
                '[source.crates-io]\nreplace-with = "vendored-sources"\n'
                '[source.vendored-sources]\ndirectory = "vendor"\n')
        wrapper = work / "rustc-wrapper"
        wrapper.write_text(WRAPPER)
        wrapper.chmod(0o755)
        trace = work / "crates.txt"
        env = dict(os.environ, RUSTC=str(compiler), RUSTC_BOOTSTRAP="1",
                   RUSTC_WRAPPER=str(wrapper), CARGO_TARGET_DIR=str(work / "target"),
                   PROBE_PLUGIN=str(plugin), PROBE_TRACE=str(trace))
        for name in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "RUSTC_WORKSPACE_WRAPPER"):
            env.pop(name, None)

        def run(*cmd, **kwargs):
            subprocess.run(cmd, check=True, text=True, cwd=work, env=env, **kwargs)

        run(compiler.with_name("cargo"), "build", "-j1", "--offline", "--target", target,
            "-Zbuild-std=core,compiler_builtins", "-Zbuild-std-features=compiler-builtins-mem")
        missing = {"core", "compiler_builtins", "soft_probe"} - set(trace.read_text().splitlines())
        if missing:
            raise SystemExit(f"missing backend invocations for {sorted(missing)}")
        prefix = f"{arch}-linux-gnu-"
        run(prefix + "as", *as_args, "-o", "entry.o", "-",
            input=f".text\n.globl _start\n_start: {entry}\n")
        run(prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe", "entry.o",
            f"target/{target}/debug/libsoft_probe.a")
        run("qemu-" + arch, *cpu, "./probe", timeout=30)
        print(f"{target} rebuilt core and compiler-builtins execution passed", flush=True)
        # Link the independent raw-register cases against this freshly
        # produced archive, including the compiler-builtins it bundles.
        run(sys.executable, Path(__file__).resolve().with_name("test-cross-softfloat.py"),
            compiler, plugin, target, work / "target" / target / "debug/libsoft_probe.a")


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    for target in targets or TARGETS:
        if target not in TARGETS:
            raise SystemExit(f"unsupported target {target}")
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target)
