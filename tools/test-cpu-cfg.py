#!/usr/bin/env python3
"""Check x86-64 CPU presets and native detection without running high-ISA binaries."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

BASE = {"fxsr", "sse", "sse2", "x87"}
V2 = BASE | {"cmpxchg16b", "lahfsahf", "popcnt", "sse3", "ssse3", "sse4.1", "sse4.2"}
V3 = V2 | {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "lzcnt", "movbe", "xsave"}
V4 = V3 | {"avx512bw", "avx512cd", "avx512dq", "avx512f", "avx512vl"}

# Build the detector for the baseline. A native build could constant-fold
# detection based on the very same target features we want to check.
NATIVE = {
    "cmpxchg16b", "avx2", "f16c", "movbe", "xsave", "avx512bw", "avx512cd",
    "amx-avx512", "amx-bf16", "amx-complex", "amx-fp16", "amx-fp8", "amx-int8",
    "amx-movrs", "amx-tile", "apxf", "avx10.1", "avx10.2", "movrs", "xop",
}
DETECT = """
#![feature(apx_target_feature, avx10_target_feature, movrs_target_feature,
           x86_amx_intrinsics, xop_target_feature)]
use std::arch::x86_64::__cpuid;
fn main() {
    macro_rules! detect {
        ($($name:tt),*) => {
            $(if std::is_x86_feature_detected!($name) { println!($name); })*
        }
    }
    detect!(FEATURES);
    if __cpuid(0x8000_0000).eax >= 0x8000_0001 && __cpuid(0x8000_0001).ecx & 1 != 0 {
        println!("lahfsahf");
    }
}
"""


RMW = """
#![feature(core_intrinsics)]
#![allow(internal_features)]
use core::intrinsics::{atomic_xadd, AtomicOrdering::SeqCst};
fn main() {
    let mut value = 0u128;
    unsafe { atomic_xadd::<_, _, { SeqCst }>(&mut value, 1u128); }
    assert_eq!(value, 1);
}
"""


def check_apx(cmd, env, native, has_apx):
    # Cranelift 0.137 uses the APX NDD form for an i64 add with two
    # register operands. Check bytes because older binutils cannot decode
    # this instruction. Never execute the forced high-ISA object.
    source = """
#![no_std]
#[unsafe(no_mangle)]
#[unsafe(link_section = ".text.rustle_apx")]
pub extern "C" fn probe(x: u64, y: u64) -> u64 { x.wrapping_add(y) }
"""
    with tempfile.TemporaryDirectory() as folder:
        for cpu, features, expected in (
            ("x86-64", "", False),
            ("x86-64", "+apxf", True),
            ("native", "", native),
            ("native", "+apxf,-apxf", False),
            ("native", "-apxf,+apxf", True),
        ):
            flags = [f"-Ctarget-cpu={cpu}"]
            if features:
                flags.append(f"-Ctarget-feature={features}")
            subprocess.run([*cmd, "--edition=2024", "--crate-type=lib", "--emit=obj=probe.o",
                            "-Cpanic=abort", "-Copt-level=3", "-Ccodegen-units=1", *flags, "-"],
                           cwd=folder, env=env, input=source, text=True, check=True, timeout=120)
            dump = subprocess.check_output(["readelf", "-x", ".text.rustle_apx", "probe.o"],
                                           cwd=folder, env=env, text=True, timeout=30)
            # The four hex groups precede the ASCII column on each line.
            code = bytes.fromhex("".join(line.split(None, 1)[1][:35] for line in dump.splitlines()
                                         if line.lstrip().startswith("0x")))
            # EVEX map 4, W=1, ND=1, opcode 01 /r with register ModR/M.
            ndd = any(code[i] == 0x62 and code[i+1] & 7 == 4 and code[i+2] & 0x80
                      and code[i+3] & 0x10 and code[i+4] == 1 and code[i+5] >= 0xc0
                      for i in range(len(code) - 5))
            if not code or ndd != (has_apx and expected):
                raise SystemExit(f"APX instruction mismatch for {cpu} {features}")


def check_tls_ld(cmd, env):
    source = """
#![no_std]
#![feature(thread_local)]
#[thread_local] static mut FIRST: u64 = 5;
#[thread_local] static mut SECOND: u64 = 19;
#[thread_local] #[unsafe(no_mangle)] pub static mut EXPOSED: u64 = 67;
unsafe extern "C" { #[thread_local] static mut OTHER: u64; }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn first() -> *mut u64 { &raw mut FIRST }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn second() -> *mut u64 { &raw mut SECOND }
#[unsafe(no_mangle)]
pub extern "C" fn imported() -> *mut u64 { &raw mut OTHER }
#[unsafe(no_mangle)]
pub extern "C" fn exposed() -> *mut u64 { &raw mut EXPOSED }
"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "caller.c").write_text("""
#include <assert.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdint.h>
_Thread_local uint64_t OTHER = 17;
#ifdef LOAD
_Thread_local uint64_t EXPOSED = 71;
static pthread_barrier_t ready;
typedef uint64_t *(*getter)(void);
static getter first, second, imported, exposed;
#else
extern _Thread_local uint64_t EXPOSED;
extern uint64_t *first(void), *second(void), *imported(void), *exposed(void);
#endif
static void check(uint64_t value) {
    assert(first() != second() && *first() == 5 && *second() == 19);
    assert(imported() == &OTHER && *imported() == 17 && exposed() == &EXPOSED);
    *first() = value;
    *second() = value + 1;
    *imported() = value + 2;
}
static void *child(void *unused) {
#ifdef LOAD
    pthread_barrier_wait(&ready);
#endif
    check(99);
    return NULL;
}
int main(void) {
    pthread_t thread;
#ifdef LOAD
    // Force glibc to allocate a new TLS block for a thread that predates the DSO.
    assert(!pthread_barrier_init(&ready, NULL, 2));
    assert(!pthread_create(&thread, NULL, child, NULL));
    void *dso = dlopen("./libtlsld.so", RTLD_NOW | RTLD_LOCAL);
    assert(dso);
    first = (getter)dlsym(dso, "first");
    second = (getter)dlsym(dso, "second");
    imported = (getter)dlsym(dso, "imported");
    exposed = (getter)dlsym(dso, "exposed");
    assert(first && second && imported && exposed);
#endif
    check(42);
#ifdef LOAD
    pthread_barrier_wait(&ready);
#else
    assert(!pthread_create(&thread, NULL, child, NULL));
#endif
    assert(!pthread_join(thread, NULL));
    assert(*first() == 42 && *second() == 43 && OTHER == 44);
}
""")
        options = dict(cwd=folder, env=env, check=True, timeout=30)
        gcc = ["gcc", "-fuse-ld=bfd", "-Wl,-z,text"]
        subprocess.run([*cmd, "--edition=2024", "--crate-type=lib", "-Cpanic=abort", "-Ccodegen-units=1",
                        "-Crelocation-model=pic", "-Ztls-model=local-dynamic", "-Zpatchable-function-entry=8,2",
                        "--emit=obj=tlsld.o,asm=tlsld.s", "-"],
                       cwd=folder, input=source, text=True, env=env, check=True, timeout=120)
        subprocess.run(["as", "--64", "--fatal-warnings", "tlsld.s", "-o", "roundtrip.o"], **options)
        for obj in ("tlsld.o", "roundtrip.o"):
            relocs = subprocess.run(["readelf", "-Wr", obj], text=True, capture_output=True, **options).stdout
            if relocs.count("R_X86_64_TLSLD ") != 2 or relocs.count("R_X86_64_DTPOFF32 ") != 2:
                raise SystemExit(f"Missing local-dynamic TLS relocations in {obj}")
            for symbol in ("OTHER", "EXPOSED"):
                if not re.search(rf"R_X86_64_TLSGD +[0-9a-fA-F]+ +{symbol} - 4", relocs):
                    raise SystemExit(f"Non-local TLS {symbol} lost dynamic resolution in {obj}")
            # BFD can relax the LD sequence in the PIE. Exercise the original resolver in a DSO too.
            subprocess.run([*gcc, "-shared", obj, "-o", "libtlsld.so"], **options)
            for link in ([obj], ["-DLOAD", "-Wl,-E", "-ldl"]):
                subprocess.run([*gcc, "-pthread", "-pie", "caller.c", *link, "-o", "caller"], **options)
                subprocess.run([root / "caller"], **options)


# AArch64 uses the same descriptor sequence for its two dynamic
# models, including references to possibly interposable slots.
ARM_TLSDESC = ["TLSDESC_ADR_PAGE21", "TLSDESC_LD64_LO12", "TLSDESC_ADD_LO12", "TLSDESC_CALL"]
ARM_TLS_MODELS = {
    "global-dynamic": ARM_TLSDESC,
    "local-dynamic": ARM_TLSDESC,
    "initial-exec": ["TLSIE_ADR_GOTTPREL_PAGE21", "TLSIE_LD64_GOTTPREL_LO12_NC"],
    "local-exec": ["TLSLE_MOVW_TPREL_G2", "TLSLE_MOVW_TPREL_G1_NC", "TLSLE_MOVW_TPREL_G0_NC"],
}


def check_tls_exec(cmd, env, *, arm=False, runner=(), linker="gcc"):
    source = """
#![no_std]
#![feature(thread_local)]
#[thread_local]
#[unsafe(no_mangle)]
pub static mut TLS: u64 = 5;
unsafe extern "C" { #[thread_local] static mut OTHER: u64; }
#[unsafe(no_mangle)]
pub extern "C" fn tls_ptr() -> *mut u64 { &raw mut TLS }
#[unsafe(no_mangle)]
pub extern "C" fn other_ptr() -> *mut u64 { &raw mut OTHER }
"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "caller.c").write_text("""
#include <stdint.h>
#include <pthread.h>
_Thread_local uint64_t OTHER = 17;
extern _Thread_local uint64_t TLS;
extern uint64_t *tls_ptr(void), *other_ptr(void);
static int check(void) {
    return tls_ptr() != &TLS || other_ptr() != &OTHER || *tls_ptr() != 5 || *other_ptr() != 17;
}
static void *worker(void *arg) {
    if (check()) return arg;
    *tls_ptr() = 42;
    *other_ptr() = 53;
    return NULL;
}
int main(void) {
    pthread_t thread;
    void *result;
    if (check()) return 1;
    *tls_ptr() = 97;
    OTHER = 31;
    if (pthread_create(&thread, NULL, worker, &thread) || pthread_join(thread, &result) || result) return 2;
    return TLS != 97 || *other_ptr() != 31;
}
""")
        options = dict(cwd=folder, env=env, check=True, timeout=30)
        gcc = [linker, "-fuse-ld=bfd", "-Wl,-z,text"]
        if arm:
            models = ARM_TLS_MODELS
            prefix, addend = "R_AARCH64_", "+ 0"
        else:
            models = {"initial-exec": ["GOTTPOFF"], "local-exec": ["TPOFF32"]}
            prefix = "R_X86_64_"
        for model, kinds in models.items():
            emit = "--emit=obj=tls.o" if arm else "--emit=obj=tls.o,asm=tls.s"
            subprocess.run([*cmd, "--edition=2024", "--crate-type=lib", "-Cpanic=abort",
                            "-Ccodegen-units=1", "-Crelocation-model=pic", f"-Ztls-model={model}",
                            emit, "-"],
                           cwd=folder, input=source, text=True, env=env, check=True, timeout=120)
            objects = ["tls.o"]
            if not arm:
                addend = "- 4" if model == "initial-exec" else "+ 0"
                subprocess.run(["as", "--64", "--fatal-warnings", "tls.s", "-o", "roundtrip.o"], **options)
                objects.append("roundtrip.o")
            for obj in objects:
                relocs = subprocess.run(["readelf", "-Wrs", obj], text=True, capture_output=True, **options).stdout
                if model.endswith("-exec") and any(tag in relocs for tag in ("TLSGD", "__tls_get_addr", "TLSDESC")):
                    raise SystemExit(f"Unexpected dynamic TLS call for {model} in {obj}")
                for symbol in ("TLS", "OTHER"):
                    for kind in kinds:
                        if not re.search(rf"{prefix}{kind} +[0-9a-fA-F]+ +{symbol} {re.escape(addend)}$", relocs, re.M):
                            raise SystemExit(f"Unexpected {model} relocation for {symbol} in {obj}")
                link = [obj]
                if model != "local-exec":
                    # A startup DSO forces a GOT or descriptor access instead of linker relaxation.
                    subprocess.run([*gcc, "-shared", obj, "-o", "libtlsfixture.so"], **options)
                    link = ["-Wl,-E", "-L.", "-ltlsfixture", "-Wl,-rpath,$ORIGIN"]
                subprocess.run([*gcc, "-pthread", "-fPIC", "-pie", "caller.c", *link, "-o", "caller"], **options)
                subprocess.run([*runner, root / "caller"], **options)


def check_models(cmd, env):
    for query, expected in (
        ("stack-protector-strategies", ["all", "strong", "none"]),
        ("relocation-models", ["pic", "default", "pie", "static"]),
        ("tls-models", ["global-dynamic", "local-dynamic", "initial-exec", "local-exec", "emulated"]),
        ("code-models", ["small", "kernel", "medium", "large"]),
    ):
        out = subprocess.check_output([*cmd, "-Zunstable-options", "--print=" + query],
                                      text=True, env=env, timeout=60)
        if re.findall(r"^    (\S+)$", out, re.M) != expected:
            raise SystemExit(f"Unexpected --print={query} output")

    # Cargo asks for all output names before choosing the actual crate type.
    probe = subprocess.run([*cmd, "-", "--crate-name", "___", "--print=file-names",
                            "-Ztls-model=local-exec", "--target", "x86_64-unknown-linux-gnu",
                            "--crate-type", "bin", "--crate-type", "rlib", "--crate-type", "dylib",
                            "--crate-type", "cdylib", "--crate-type", "staticlib", "--crate-type", "proc-macro",
                            "--print=sysroot", "--print=split-debuginfo", "--print=crate-name",
                            "--print=cfg", "-Wwarnings"],
                           input="", text=True, capture_output=True, env=env, timeout=60)
    if probe.returncode or "lib___.so" not in probe.stdout.splitlines():
        raise SystemExit("Failed local-exec Cargo file-name probe")

    # Inspect an unlinked object so the linker cannot relax TLSGD to local-exec.
    source = """
#![no_std]
#![feature(thread_local)]
#[thread_local]
#[unsafe(no_mangle)]
pub static mut TLS: u64 = 5;
unsafe extern "C" { static EXTERN: i32; }
#[unsafe(no_mangle)]
pub extern "C" fn extern_ptr() -> *const i32 { &raw const EXTERN }
#[unsafe(no_mangle)]
pub extern "C" fn tls_ptr() -> *mut u64 { &raw mut TLS }
"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "caller.c").write_text("""
#include <stdint.h>
const int32_t EXTERN = 42;
extern const int32_t *extern_ptr(void);
extern uint64_t *tls_ptr(void);
int main(void) {
    if (extern_ptr() != &EXTERN || *extern_ptr() != 42 || *tls_ptr() != 5) return 1;
    *tls_ptr() = 97;
    return *tls_ptr() != 97;
}
""")
        flags = [*cmd, "--edition=2024", "--crate-type=lib", "-Cpanic=abort",
                 "-Ztls-model=global-dynamic", "-Ccodegen-units=1"]
        for model in ("pic", "pie", "static", "default"):
            subprocess.run([*flags, "--emit=obj=model.o,asm=model.s", "-Ccode-model=small",
                            f"-Crelocation-model={model}", "-"],
                           cwd=folder, input=source, text=True, env=env, check=True, timeout=120)
            subprocess.run(["as", "--64", "--fatal-warnings", "model.s", "-o", "roundtrip.o"],
                           cwd=folder, env=env, check=True, timeout=30)
            address = "64" if model == "static" else "GOTPCREL"
            output = "-no-pie" if model == "static" else "-pie"
            for obj in ("model.o", "roundtrip.o"):
                relocs = subprocess.check_output(["readelf", "-Wr", obj], cwd=folder,
                                                 text=True, env=env, timeout=30)
                # As in rustc's LLVM backend, a definition in the executable
                # uses local-exec even with -Ztls-model=global-dynamic.
                if model in ("static", "pie"):
                    tls = (("TPOFF32", "TLS", "+ 0"),)
                    if "TLSGD" in relocs or "__tls_get_addr" in relocs:
                        raise SystemExit(f"Unexpected dynamic TLS for {model} in {obj}")
                else:
                    tls = (("TLSGD", "TLS", "- 4"), ("PLT32", "__tls_get_addr", "- 4"))
                for kind, symbol, addend in ((address, "EXTERN", "+ 0" if model == "static" else "- 4"), *tls):
                    if not re.search(rf"R_X86_64_{kind} +[0-9a-fA-F]+ +{symbol} {re.escape(addend)}$", relocs, re.M):
                        raise SystemExit(f"Unexpected {model} relocation for {symbol} in {obj}")
                subprocess.run(["gcc", "-fuse-ld=bfd", "-Wl,-z,text", output, "caller.c", obj, "-o", "caller"],
                               cwd=folder, env=env, check=True, timeout=30)
                subprocess.run([root / "caller"], cwd=folder, env=env, check=True, timeout=10)

        # Put writable private data and a C definition outside the signed
        # RIP-relative range, without allocating a multi-gigabyte file.
        far = """
#![no_std]
#[unsafe(link_section = ".far_data")]
static mut LOCAL: u64 = 41;
unsafe extern "C" { static mut FOREIGN: u64; }
#[unsafe(no_mangle)]
pub unsafe extern "C" fn advance() -> u64 {
    unsafe {
        let old = LOCAL;
        LOCAL = old + 1;
        FOREIGN += old;
        FOREIGN
    }
}
"""
        (root / "far.c").write_text("""
#include <stdint.h>
__attribute__((section(".far_data"))) uint64_t FOREIGN = 1;
extern uint64_t advance(void);
int main(void) { return advance() != 42 || advance() != 84; }
""")
        for model in ("pic", "pie", "static"):
            subprocess.run([*flags, "--emit=obj=far.o,asm=far.s", "-Ccode-model=medium",
                            "-Coverflow-checks=no", "-Cdebug-assertions=no",
                            f"-Crelocation-model={model}", "-"],
                           cwd=folder, input=far, text=True, env=env, check=True, timeout=120)
            subprocess.run(["as", "--64", "--fatal-warnings", "far.s", "-o", "again.o"],
                           cwd=folder, env=env, check=True, timeout=30)
            for obj in ("far.o", "again.o"):
                # Fix the text base to test the actual distance. PIC objects
                # are valid inputs to this non-PIE executable too.
                subprocess.run(["gcc", "-no-pie", "-fuse-ld=bfd", "-Wl,--no-relax",
                                "-Wl,--section-start=.far_data=0x110000000", "far.c", obj,
                                "-o", "distant"], cwd=folder, env=env, check=True, timeout=30)
                subprocess.run([root / "distant"], cwd=folder, env=env, check=True, timeout=10)

        # Kernel code and data live in the top 2 GiB. Link both object
        # paths at their real addresses, then execute the same code low.
        kernel = """
#![no_std]
unsafe extern "C" { static IMPORTED: u64; fn callee(x: u64) -> u64; }
#[unsafe(no_mangle)]
pub static LOCAL: u64 = 19;
#[unsafe(no_mangle)]
pub extern "C" fn entry() -> u64 {
    unsafe { callee(core::ptr::read_volatile(&raw const LOCAL).wrapping_add(IMPORTED)) }
}
"""
        (root / "support.c").write_text("""
const unsigned long IMPORTED = 22;
unsigned long callee(unsigned long x) { return x + 1; }
extern unsigned long entry(void);
int main(void) { return entry() != 42; }
""")
        subprocess.run(["gcc", "-ffreestanding", "-fno-pic", "-mcmodel=kernel", "-mno-red-zone",
                        "-c", "support.c"], cwd=folder, env=env, check=True, timeout=30)
        for model in ("static", "pic"):
            subprocess.run([*flags, "--emit=obj=kernel.o,asm=kernel.s", "-Ccode-model=kernel",
                            "-Cno-redzone=yes", "-Cdebug-assertions=no", f"-Crelocation-model={model}", "-"],
                           cwd=folder, input=kernel, text=True, env=env, check=True, timeout=120)
            subprocess.run(["as", "--64", "--fatal-warnings", "kernel.s", "-o", "reassembled.o"],
                           cwd=folder, env=env, check=True, timeout=30)
            for obj in ("kernel.o", "reassembled.o"):
                subprocess.run(["ld.bfd", "--no-relax", "-Ttext=0xffffffff80100000",
                                "-Tdata=0xfffffffff0000000", "-e", "entry", obj, "support.o",
                                "-o", "high"], cwd=folder, env=env, check=True, timeout=30)
                subprocess.run(["gcc", "-no-pie", "-fuse-ld=bfd", obj, "support.o", "-o", "low"],
                               cwd=folder, env=env, check=True, timeout=30)
                subprocess.run([root / "low"], cwd=folder, env=env, check=True, timeout=10)

        # Both a local call and an imported call cross the 4 GiB boundary.
        # Keep .eh_frame enabled for Rust. GNU C's default PC32 CFI for
        # the distant helper and the linker's 32-bit index cannot span it.
        large = """
#![no_std]
unsafe extern "C" { fn other(x: u64) -> u64; }
#[unsafe(no_mangle)]
pub extern "C" fn first(x: u64) -> u64 { unsafe { other(x) } }
#[unsafe(no_mangle)]
pub extern "C" fn second(x: u64) -> u64 { third(x) }
#[unsafe(no_mangle)]
#[unsafe(link_section = ".far_text")]
#[inline(never)]
pub extern "C" fn third(x: u64) -> u64 { x.wrapping_add(1) }
"""
        (root / "large.c").write_text("""
extern unsigned long first(unsigned long), second(unsigned long);
__attribute__((section(".distant"))) unsigned long other(unsigned long x) { return x + 1; }
int main(void) { return first(41) != 42 || second(41) != 42; }
""")
        # Entry and body FDEs must both reach .far_text across the 2 GiB gap.
        subprocess.run([*flags, "--emit=obj=large.o,asm=large.s", "-Ccode-model=large",
                        "-Zpatchable-function-entry=7,3",
                        "-Cforce-unwind-tables=yes", "-Crelocation-model=static", "-"],
                       cwd=folder, input=large, text=True, env=env, check=True, timeout=120)
        subprocess.run(["as", "--64", "--fatal-warnings", "large.s", "-o", "large-asm.o"],
                       cwd=folder, env=env, check=True, timeout=30)
        for obj in ("large.o", "large-asm.o"):
            subprocess.run(["gcc", "-no-pie", "-fuse-ld=bfd", "-fno-asynchronous-unwind-tables",
                            "-Wl,--no-eh-frame-hdr", "-Wl,--section-start=.far_text=0x110000000",
                            "-Wl,--section-start=.distant=0x220000000", "large.c", obj, "-o", "wide"],
                           cwd=folder, env=env, check=True, timeout=30)
            subprocess.run([root / "wide"], cwd=folder, env=env, check=True, timeout=10)

        # Check rustc's own executable link as well as the C driver above.
        # No explicit -pie here. rustc must choose the link mode itself.
        binary = root / "pie"
        subprocess.run([*cmd, "--edition=2024", "-Crelocation-model=pie", "-Clinker=gcc",
                        "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                        "-Clink-arg=-Wl,-z,text", "-o", binary, "-"],
                       input="static VALUE: u32 = 42; fn main() { assert_eq!(*std::hint::black_box(&VALUE), 42); }",
                       text=True, env=env, cwd=folder, check=True, timeout=180)
        elf = subprocess.check_output(["readelf", "-Whd", binary], text=True,
                                      env=dict(env, LC_ALL="C"), timeout=30)
        if (not re.search(r"^\s*Type:\s+DYN\b", elf, re.M)
                or not re.search(r"\(FLAGS_1\).*\bPIE\b", elf) or "TEXTREL" in elf):
            raise SystemExit("Expected a position-independent executable without text relocations")
        subprocess.run([binary], cwd=folder, env=env, check=True, timeout=10)

        for choices, diagnostic in (
            (["-Crelocation-model=pic", "-Ccode-model=large"], "-Ccode-model=small"),
            (["-Ccode-model=tiny"], "-Ccode-model=small"),
            (["-Crelocation-model=dynamic-no-pic"], "-Crelocation-model=pic"),
            (["-Ztls-model=local-exec", "--crate-type=cdylib"], "local-exec TLS cannot"),
        ):
            bad = subprocess.run([*flags, *choices, "--emit=metadata=bad.rmeta,obj=bad.o", "-"],
                                 cwd=folder, input=source, text=True, capture_output=True, env=env, timeout=60)
            if bad.returncode != 1 or diagnostic not in bad.stderr or any(root.glob("bad.*")):
                raise SystemExit(f"Expected an early diagnostic for {choices}")


def check_float_abi(cmd, env):
    source = """
#![no_std]
#[unsafe(no_mangle)]
pub fn add(x: f64, y: f64) -> f64 { x + y }
"""
    with tempfile.TemporaryDirectory() as folder:
        flags = [*cmd, "--edition=2024", "--crate-type=lib", "-Ctarget-cpu=x86-64",
                 "--emit=metadata=add.rmeta,obj=add.o"]
        for toggles, diagnostic in (
            (["-sse"], "requires -Ctarget-feature=+sse2"),
            (["-sse2"], "requires -Ctarget-feature=+sse2"),
            (["+avx2", "-sse2"], "requires -Ctarget-feature=+sse2"),
            (["-x87"], "requires -Ctarget-feature=+x87"),
            (["+soft-float"], "forbids -Ctarget-feature=+soft-float"),
        ):
            options = [f"-Ctarget-feature={value}" for value in toggles]
            bad = subprocess.run([*flags, *options, "-"], cwd=folder, input=source, text=True,
                                 env=env, capture_output=True, timeout=60)
            if bad.returncode != 1 or diagnostic not in bad.stderr or any(Path(folder).glob("add.*")):
                raise SystemExit(f"Expected an early ABI diagnostic for {toggles}")
        subprocess.run([*flags, "-Ctarget-feature=-sse,-x87", "-Ctarget-feature=+sse2,+x87", "-"],
                       cwd=folder, input=source, text=True, env=env, timeout=60, check=True)


def check(compiler, backend):
    cmd = [compiler.resolve(strict=True)]
    if backend:
        cmd.append(f"-Zcodegen-backend={backend.resolve(strict=True)}")
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")

    version = subprocess.check_output([*cmd, "-vV"], text=True, env=env, timeout=60)
    has_apx = not re.search(r"^Cranelift version: 0\.135\.0(?: |$)", version, re.M)
    ohm = bool(re.search(r"^release: 1\.100\.0-dev$", version, re.M))
    check_models(cmd, env)
    check_tls_exec(cmd, env)
    check_tls_ld(cmd, env)
    check_float_abi(cmd, env)

    def cfg(cpu, *extra):
        output = subprocess.check_output([*cmd, f"-Ctarget-cpu={cpu}", *extra, "--print", "cfg"],
                                         text=True, env=env, timeout=60)
        return set(re.findall(r'^target_feature="([^"]+)"$', output, re.M))

    for cpu, expected, extra in (
        ("x86-64", BASE, ()),
        ("x86-64", BASE, ("-Ctarget-feature=-sse2,+sse2",)),
        ("x86-64", BASE, ("-Ctarget-feature=+soft-float,-soft-float",)),
        ("x86-64-v2", V2, ()),
        ("x86-64-v3", V3, ()),
        ("x86-64-v4", V4, ()),
        ("x86-64-v4", V3, ("-Ctarget-feature=-avx512f",)),
        ("x86-64-v3", V3 - {"cmpxchg16b", "movbe", "xsave", "f16c"},
         ("-Ctarget-feature=-cmpxchg16b,-movbe,-xsave,-f16c",)),
        ("x86-64-v2", V2 | {"avx", "avx2"}, ("-Ctarget-feature=+avx2",)),
    ):
        actual = cfg(cpu, *extra)
        if actual != expected:
            raise SystemExit(f"Unexpected cfg for {cpu} {extra}: missing {sorted(expected - actual)}, "
                             f"extra {sorted(actual - expected)}")
    presets = Path(__file__).with_name("cpu-presets.txt").read_text().splitlines()
    aliases_clif = {"baseline", "icelake", "sse3", "ssse3", "sse41", "sse42"}
    cpus = {"native"} | aliases_clif
    available = {"apxf", "rtm", "crt-static"}
    for line in presets:
        aliases, features = line.split(": ")
        cpus.update(aliases.split())
        expected = set(features.split())
        if ohm:
            # The shared presets come from 1.102. These two Rust feature
            # names are absent from the pinned Ohm compiler's cfg table.
            expected -= {"movdir64b", "movdiri"}
        available.update(expected)
        for cpu in aliases.split():
            if cpu in {"haswell", "znver3", "znver5", "sapphirerapids", "skylake_avx512"}:
                if cfg(cpu) != expected:
                    raise SystemExit(f"Unexpected target features for {cpu}")

    for query, expected in (("target-cpus", cpus), ("target-features", available)):
        output = subprocess.check_output([*cmd, "--print", query], text=True, env=env, timeout=60)
        names = [line.split()[0] for line in output.splitlines() if line.startswith("    ")]
        if set(names) != expected or len(names) != len(expected):
            raise SystemExit(f"Unexpected --print={query} output: missing {sorted(expected - set(names))}, "
                             f"extra {sorted(set(names) - expected)} or duplicate entries")
        if query == "target-cpus":
            overridden = subprocess.check_output(
                [*cmd, "-Ctarget-cpu=x86-64-v2", "--print=target-cpus"],
                text=True, env=env, timeout=60)
            for listing in (output, overridden):
                defaults = re.findall(r"^    (\S+) +- This is the default target CPU\b", listing, re.M)
                if defaults != ["x86-64"]:
                    raise SystemExit("Expected only x86-64 to be marked as the target default")
        if query == "target-features":
            apx_description = ("Rust cfg and Cranelift ISA setting" if has_apx else
                               "Rust cfg without a separate Cranelift ISA setting")
            for name, description in (("apxf", apx_description),
                                      ("avx2", "Rust cfg and Cranelift ISA setting"),
                                      ("aes", "Rust cfg without a separate Cranelift ISA setting")):
                if not re.search(rf"^    {name} +- {re.escape(description)}", output, re.M):
                    raise SystemExit(f"Missing ISA distinction for {name}")

    for alias in sorted(aliases_clif):
        if not BASE <= cfg(alias):
            raise SystemExit(f"Missing baseline features for {alias}")
    if not {"crt-static", "rtm", "apxf"} <= cfg("native", "-Ctarget-feature=+rtm,+crt-static,+apxf"):
        raise SystemExit("Lost native or Rust-only target features")
    for option, hint in (
        ("-Ctarget-cpu=rustle-unknown", "--print=target-cpus"),
        ("-Ctarget-cpu=has_avx2", "--print=target-cpus"),
        ("-Ctarget-feature=+unknown-rustle", "--print=target-features"),
        ("-Ctarget-feature=-unknown-rustle", "--print=target-features"),
        ("-Ctarget-feature=+retpoline-indirect-calls", "--print=target-features"),
    ):
        result = subprocess.run([*cmd, option, "--print=cfg"], text=True, env=env,
                                capture_output=True, timeout=60)
        if result.returncode != 1 or option not in result.stderr or hint not in result.stderr:
            raise SystemExit(f"Missing diagnostic for {option}: {result.stderr}")
    with tempfile.TemporaryDirectory() as folder:
        binary = Path(folder) / "detect"
        subprocess.run([*cmd, "--edition=2024", "-Ctarget-cpu=x86-64", "-Clinker=gcc",
                        "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-o", binary, "-"],
                       env=env, input=DETECT.replace("FEATURES", ", ".join(f'"{f}"' for f in sorted(NATIVE))),
                       cwd=folder, text=True, check=True, timeout=180)
        detected = set(subprocess.check_output([binary], text=True, env=env, timeout=30).splitlines())
        actual = cfg("native") & (NATIVE | {"lahfsahf"})
        if actual != detected:
            raise SystemExit(f"Native cfg differs from CPU detection for {sorted(actual ^ detected)}")

        check_apx(cmd, env, "apxf" in detected, has_apx)

        if backend:
            # Explicitly disable a feature normally included in v2. The
            # backend must reject the RMW before CLIF instruction selection.
            obj = Path(folder) / "rmw.o"
            result = subprocess.run(
                [*cmd, "--edition=2024", "-Ctarget-cpu=x86-64-v2", "-Ctarget-feature=-cmpxchg16b",
                 "--emit=obj", "-o", obj, "-"],
                cwd=folder, env=env, input=RMW, text=True, capture_output=True, timeout=180)
            message = "128-bit atomic read-modify-write requires -Ctarget-feature=+cmpxchg16b"
            if (result.returncode != 1 or obj.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit("Expected a compile error for 128-bit RMW without CMPXCHG16B")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rustc", type=Path)
    parser.add_argument("backend", type=Path, nargs="?", help="omit for the compiler's default backend")
    args = parser.parse_args()
    check(args.rustc, args.backend)
