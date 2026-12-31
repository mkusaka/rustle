"""Build core, compiler-builtins and a no_std program with the selected backend."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TARGETS = {
    "aarch64-unknown-none-softfloat": (
        "aarch64", [], "bl run_probe; mov x8, #93; svc #0", []),
    "aarch64v8r-unknown-none-softfloat": (
        "aarch64", [], "bl run_probe; mov x8, #93; svc #0", []),
    "riscv64im-unknown-none-elf": (
        "riscv64", ["-march=rv64im", "-mabi=lp64"], "call run_probe; li a7, 93; ecall",
        ["-cpu", "sifive-e51,a=false,c=false"]),
    "riscv64imac-unknown-nuttx-elf": (
        "riscv64", ["-march=rv64imac", "-mabi=lp64"], "call run_probe; li a7, 93; ecall",
        ["-cpu", "sifive-e51"]),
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
#![feature(f16, f128, core_intrinsics, portable_simd, repr_simd, c_variadic_int128)]
#![allow(internal_features)]
mod vectors;
use core::hint::black_box;
use core::sync::atomic::{AtomicU8, AtomicU16, AtomicU32, AtomicU64, Ordering};

use core::ffi::VaList;

#[inline(never)]
unsafe fn scan(args: &mut VaList<'_>) -> bool {
    unsafe {
        args.next_arg::<u64>() == 42
            && args.next_arg::<f64>().to_bits() == (-0.0f64).to_bits()
            && args.next_arg::<u128>() == 0xfeedaffedeadbabe123456789abcdef0
            && args.next_arg::<i32>() == -7
            && args.next_arg::<f64>() == 2.25
            && args.next_arg::<u64>() == 77
            && args.next_arg::<f64>().to_bits() == 0x7ff8_1111_2222_3333
            && args.next_arg::<u128>() == 0x0123456789abcdef0011223344556677
    }
}

#[inline(never)]
unsafe extern "C" fn mixed(fixed: f64, mut args: ...) -> bool {
    unsafe { fixed == 1.5 && scan(&mut args.clone()) && scan(&mut args) }
}

fn check_varargs() -> bool {
    unsafe {
        mixed(black_box(1.5), 42u64, -0.0f64, 0xfeedaffedeadbabe123456789abcdef0u128,
              -7i32, 2.25f64, 77u64, f64::from_bits(0x7ff8_1111_2222_3333),
              0x0123456789abcdef0011223344556677u128)
    }
}

static A8: AtomicU8 = AtomicU8::new(0);
static A16: AtomicU16 = AtomicU16::new(0);
static A32: AtomicU32 = AtomicU32::new(0);
static A64: AtomicU64 = AtomicU64::new(0);

#[panic_handler]
fn halt(_: &core::panic::PanicInfo<'_>) -> ! {
    loop { core::hint::spin_loop() }
}

fn check_duration() -> usize {
    use core::time::Duration;
    for (s, nanos) in black_box([
        (0u64, 1u32), (1, 0), (1 << 55, 500_000_000), (u64::MAX, 999_999_999),
    ]) {
        let total = u128::from(s) * 1_000_000_000 + u128::from(nanos);
        let d = Duration::from_nanos_u128(total);
        if d.as_secs() != s || d.subsec_nanos() != nanos || d.as_nanos() != total {
            return 10;
        }
        if d.as_millis() != total / 1_000_000 || d.as_micros() != total / 1_000
            || d.checked_div(3).unwrap().as_nanos() != total / 3 {
            return 11;
        }
    }
    let max = black_box(Duration::MAX);
    if max.checked_add(Duration::from_nanos(1)).is_some()
        || max.saturating_mul(2) != max || max.checked_div(0).is_some() {
        return 12;
    }
    // Exact binary fractions land halfway between adjacent nanoseconds.
    // Both ties must select the even integer, in opposite directions.
    for (seconds, ns) in black_box([(-0.0, 0), (1.0 / 1024.0, 976_562), (3.0 / 1024.0, 2_929_688)]) {
        if Duration::try_from_secs_f64(seconds).ok() != Some(Duration::from_nanos(ns))
            || Duration::try_from_secs_f32(seconds as f32).ok() != Some(Duration::from_nanos(ns)) {
            return 13;
        }
    }
    for seconds in black_box([-1.0, f64::NAN, f64::INFINITY, 18_446_744_073_709_551_616.0]) {
        if Duration::try_from_secs_f64(seconds).is_ok() {
            return 14;
        }
    }
    0
}

#[unsafe(no_mangle)]
pub extern "C" fn run_probe() -> usize {
    A8.store(black_box(0x89), Ordering::Relaxed);
    A16.store(black_box(0x9001), Ordering::Release);
    A32.store(black_box(0xbad1_2345), Ordering::SeqCst);
    A64.store(black_box(0xffff_ffff_aaaa_5555), Ordering::SeqCst);
    if A8.load(Ordering::Relaxed) != 0x89 || A16.load(Ordering::Acquire) != 0x9001
        || A32.load(Ordering::SeqCst) != 0xbad1_2345
        || A64.load(Ordering::SeqCst) != 0xffff_ffff_aaaa_5555 {
        return 2;
    }
    let x = black_box(9u64) as f64;
    let y = black_box(1.5f32) as f64;
    let difference = x * y - x / y;
    let ok = (difference + 0.5) == 8.0 && difference < x && difference as u64 == 7
        && (black_box(f64::NAN) as i32) == 0
        && (black_box(f32::INFINITY) as i8) == i8::MAX
        && black_box(-0.5f32).abs() == 0.5
        && core::intrinsics::sqrt(black_box(2.25f16)) == 1.5
        && core::intrinsics::powi(black_box(-2.0f16), black_box(-3)) == -0.125
        && core::intrinsics::powi(black_box(-1.0f128), black_box(i32::MIN)) == 1.0
        && core::intrinsics::fma(black_box(2.0f128), 3.0, -1.0) == 5.0;
    if !ok { return 1; }
    if !check_varargs() { return 3; }
    let status = check_duration();
    if status != 0 { return status; }
    vectors::run()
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


def check(compiler, plugin, target, lto=False):
    arch, as_args, entry, cpu = TARGETS[target]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "src").mkdir()
        (work / "src/lib.rs").write_text(SOURCE)
        (work / "src/vectors.rs").write_bytes(
            Path(__file__).resolve().with_name("softfloat-vectors.rs").read_bytes())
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

        build = [compiler.with_name("cargo"), "build", "-j1", "--offline", "--target", target,
                 "-Zbuild-std=core,compiler_builtins", "-Zbuild-std-features=compiler-builtins-mem"]
        run(*build)
        missing = {"core", "compiler_builtins", "soft_probe"} - set(trace.read_text().splitlines())
        if missing:
            raise SystemExit(f"missing backend invocations for {sorted(missing)}")
        prefix = f"{arch}-linux-gnu-"
        run(prefix + "as", *as_args, "-o", "entry.o", "-",
            input=f".text\n.globl _start\n_start: {entry}\n")
        run(prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe", "entry.o",
            f"target/{target}/debug/libsoft_probe.a")
        run("qemu-" + arch, *cpu, "./probe", timeout=30)
        print(f"{target} rebuilt core, compiler-builtins, VaList, Duration and portable SIMD execution passed", flush=True)
        # Link the independent raw-register cases against this freshly
        # produced archive, including the compiler-builtins it bundles.
        run(sys.executable, Path(__file__).resolve().with_name("test-cross-softfloat.py"),
            compiler, plugin, target, work / "target" / target / "debug/libsoft_probe.a")

        if lto:
            run(sys.executable, Path(__file__).resolve().with_name("probe-bare-lto.py"),
                compiler, plugin, target, work / "target" / target / "debug")

        if target == "riscv64im-unknown-none-elf":
            # Direct intrinsics bypass the atomic API's cfg guards. Reject
            # RMW and CAS without A and scalar accesses wider than XLEN.
            for operation, expected in (
                ("atomic_load::<u128, { SeqCst }, false>(p)", "128bit atomics not yet supported"),
                ("atomic_store::<u128, { SeqCst }, false>(p, 1)", "128bit atomics not yet supported"),
                ("atomic_xadd::<u64, u64, { SeqCst }>(p.cast(), 1)", "require target feature a"),
                ("atomic_cxchg::<u64, { SeqCst }, { SeqCst }>(p.cast(), 1, 2)", "require target feature a"),
            ):
                (work / "src/lib.rs").write_text(SOURCE + f"""
#[unsafe(no_mangle)]
pub unsafe fn unsupported(p: *mut u128) {{
    use core::intrinsics::{{self, AtomicOrdering::SeqCst}};
    unsafe {{ let _ = intrinsics::{operation}; }}
}}
""")
                result = subprocess.run(build, cwd=work, env=env, text=True, capture_output=True)
                if (not result.returncode or expected not in result.stderr
                        or "panicked" in result.stderr or "internal compiler error" in result.stderr):
                    raise SystemExit(f"expected {expected} for {operation}: {result.stderr}")
            print(f"{target} rejected unsupported atomic intrinsics", flush=True)


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    lto = "--lto" in targets
    if lto:
        targets.remove("--lto")
    for target in targets or ("aarch64-unknown-none-softfloat", "riscv64imac-unknown-none-elf"):
        if target not in TARGETS:
            raise SystemExit(f"unsupported target {target}")
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target, lto)
