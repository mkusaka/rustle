"""Validate optional GNU libasan access callbacks without printing addresses."""
from pathlib import Path
import os
import runpy
import subprocess
import sys
import tempfile

compiler, backend = (Path(x).resolve(strict=True) for x in sys.argv[1:])
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C",
           ASAN_OPTIONS="detect_leaks=0:exitcode=87:halt_on_error=1")
flags = ["-Zsanitizer=address", "-Zexternal-clangrt",
         "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state"]
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", source]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, capture_output=True, timeout=120)

    for invalid in (flags[:-1], flags[::2], [*flags, "-Zsanitizer-recover=memory"],
                    [*flags, "-Ctarget-feature=+crt-static"]):
        result = run(*cmd, *invalid, "--emit=obj", "-o", "bad.o")
        if (not result.returncode or b"internal compiler error" in result.stderr
                or (Path(tmp) / "bad.o").exists()):
            raise SystemExit("Expected a diagnostic for the unsupported address configuration")
    for level in (0, 3):
        result = run(*cmd, *flags, f"-Copt-level={level}", "-o", "probe")
        if result.returncode:
            raise SystemExit(f"Failed to compile libasan probe at level {level}")
        if b"libasan.so" not in run("readelf", "-d", "probe").stdout:
            raise SystemExit("Expected a dynamic libasan dependency")
        if run("./probe").returncode:
            raise SystemExit("Clean and exempted accesses must succeed")
        for mode in ("read", "write"):
            report = run("./probe", mode)
            if (report.returncode != 87 or b"AddressSanitizer: use-after-poison" not in report.stderr
                    or f"{mode.upper()} of size 8".encode() not in report.stderr):
                raise SystemExit(f"Expected an 8-byte {mode} report at level {level}")
        recovered = run(*cmd, *flags, "-Zsanitizer-recover=address", f"-Copt-level={level}", "-o", "recover")
        if recovered.returncode:
            raise SystemExit(f"Failed to compile recovering libasan probe at level {level}")
        for mode in ("read", "write"):
            report = subprocess.run(["./recover", mode], cwd=tmp, capture_output=True, timeout=120,
                                    env=dict(env, ASAN_OPTIONS="detect_leaks=0:halt_on_error=0"))
            if (report.returncode or report.stderr.count(b"ERROR: AddressSanitizer: use-after-poison") != 1
                    or f"{mode.upper()} of size 8".encode() not in report.stderr):
                raise SystemExit(f"Expected one recoverable {mode} report at level {level}")
        print(f"Verified libasan clean, exempt, fatal and recoverable accesses at level {level}")

# On the gnuasan target, rustc enables address checks by default. Use
# no_core so the test needs no target std or bundled runtime archive.

fixture = b"#![no_main]\n" + runpy.run_path(str(source.with_name("target-matrix.py")))["SOURCE"] + b"""
impl Copy for u64 {}
#[unsafe(no_mangle)] pub unsafe extern "C" fn copy_word(p:*const u64, q:*mut u64) {
    unsafe { *q = *p; }
}
#[unsafe(no_mangle)] pub extern "C" fn main() -> i32 {
    let x = 0u64; let mut y = 9u64;
    unsafe { copy_word(&raw const x, &raw mut y); }
    y as i32
}
"""
with tempfile.TemporaryDirectory() as tmp:
    Path(tmp, "probe.rs").write_bytes(fixture)
    args = [*cmd[:-1], "--target=x86_64-unknown-linux-gnuasan", "-Cpanic=abort",
            "-Zunstable-options", "-Clink-arg=-lc", "probe.rs"]
    for level in (0, 3):
        build = [*args, f"-Copt-level={level}"]
        obj = run(*build, "--emit=obj", "-o", "probe.o")
        if obj.returncode:
            raise SystemExit("Failed to emit gnuasan object")
        imports = run("nm", "-u", "probe.o").stdout.split()
        if not {b"__asan_init", b"__asan_version_mismatch_check_v8", b"__asan_loadN", b"__asan_storeN"}.issubset(imports):
            raise SystemExit("Missing default address checks on gnuasan")
        rejected = run(*build, "--emit=obj,link", "-o", "implicit")
        if not rejected.returncode or b"-Zsanitizer is not supported" not in rejected.stderr:
            raise SystemExit("Expected rejection of implicit sanitizer runtime linkage")
        linked = run(*build, *flags[1:], "-o", "explicit")
        if linked.returncode or b"libasan.so" not in run("readelf", "-d", "explicit").stdout:
            raise SystemExit("Expected an explicit system runtime for gnuasan")
        if run("./explicit").returncode:
            raise SystemExit("Failed to execute gnuasan probe")

# Record the outlined TSan events without depending on whether a system
# ThreadSanitizer runtime can reserve its shadow mapping on the CI host.
recorder = r"""
#include <stdint.h>
#include <stddef.h>
extern void copy_word(const uint64_t *, uint64_t *);
static uint64_t source_word = 97, destination_word;
static int ready, depth, reads, writes, errors;
void __tsan_init(void) { ready = 1; }
void __tsan_func_entry(void *pc) { if (!pc || !ready) ++errors; ++depth; }
void __tsan_func_exit(void) { if (--depth < 0) ++errors; }
void __tsan_read_range(void *address, size_t size) {
    if (address == &source_word) {
        if (size != 8 || depth != 1 || writes) ++errors;
        ++reads;
    }
}
void __tsan_write_range(void *address, size_t size) {
    if (address == &destination_word) {
        if (size != 8 || depth != 1 || reads != 1 || destination_word) ++errors;
        ++writes;
    }
}
int main(void) {
    copy_word(&source_word, &destination_word);
    return errors || depth || reads != 1 || writes != 1 || destination_word != 97;
}
"""
with tempfile.TemporaryDirectory() as tmp:
    copy = fixture.split(b'#[unsafe(no_mangle)] pub extern "C" fn main')[0]
    asm = b"#![feature(rustc_attrs)]\n" + copy.replace(
        b"impl Copy for u64 {}", b"#[rustc_builtin_macro] macro_rules! asm { () => {} }\nimpl Copy for u64 {}"
    ).replace(b"*q = *p;", b'let x = *p; asm!("nop", options(nostack)); *q = x;')
    Path(tmp, "probe.rs").write_bytes(asm)
    Path(tmp, "record.c").write_text(recorder)
    args = [*cmd[:3], "--target=x86_64-unknown-linux-gnutsan", "--crate-type=lib",
            "-Cpanic=abort", "probe.rs"]
    for level in (0, 3):
        build = [*args, f"-Copt-level={level}"]
        if run(*build, "--emit=obj", "-o", "probe.o").returncode:
            raise SystemExit("Failed to emit gnutsan object")
        if run("gcc", "record.c", "probe.o", "-o", "record").returncode or run("./record").returncode:
            raise SystemExit("Unexpected TSan callbacks or memory effects")
    for opts in (["--emit=obj,link"], ["--emit=obj", "-Cpanic=unwind"]):
        result = run(*args, *opts)
        if not result.returncode or b"-Zsanitizer is not supported" not in result.stderr:
            raise SystemExit("Expected rejection outside the gnutsan object subset")

# Force the system runtime onto the dynamic link line. The normal test
# checks the ELF dependencies without requiring a free shadow address range.
with tempfile.TemporaryDirectory() as tmp:
    Path(tmp, "probe.rs").write_bytes(fixture)
    args = [*cmd[:-1], "-Cpanic=abort",
            "-Zunstable-options", "-Clink-arg=-lc", "-Crelocation-model=static",
            "-Clink-arg=-no-pie", "probe.rs"]
    runtime = ["-Zexternal-clangrt",
               "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"]
    for target in ("x86_64-unknown-linux-gnutsan", "x86_64-unknown-linux-gnu"):
        link = [*args, f"--target={target}"]
        if target == "x86_64-unknown-linux-gnu":
            link.append("-Zsanitizer=thread")
        for opts in ([], runtime[:1], runtime[1:], [*runtime, "--crate-type=cdylib"],
                     [*runtime, "-Ctarget-feature=+crt-static"], [*runtime, "-Cpanic=unwind"]):
            result = run(*link, *opts, "-o", "bad")
            if (not result.returncode or b"internal compiler error" in result.stderr
                    or b"linking with" in result.stderr or Path(tmp, "bad").exists()):
                raise SystemExit("Expected rejection before linking unsupported TSan settings")
        for level in (0, 3):
            archive = run(*link, *runtime, "--crate-type=rlib", f"-Copt-level={level}", "-o", "libprobe.rlib")
            if archive.returncode or b"__tsan_read_range" not in run("nm", "-u", "libprobe.rlib").stdout:
                raise SystemExit("Expected instrumented TSan rlib")
            linked = run(*link, *runtime, f"-Copt-level={level}", "-o", "probe")
            if linked.returncode:
                raise SystemExit("Failed to link the explicit TSan runtime")
            dynamic = run("readelf", "-d", "probe").stdout
            needed = [line for line in dynamic.splitlines() if b"NEEDED" in line]
            if not needed or b"libtsan.so" not in needed[0] or b"LLVM" in dynamic or b"clang_rt" in dynamic:
                raise SystemExit("Expected system TSan before libc")
            if env.get("RUSTLE_TEST_SYSTEM_TSAN") == "1" and run("./probe").returncode:
                raise SystemExit("Failed to execute gnutsan probe")
            print(f"Verified explicit system libtsan linkage for {target} at level {level}")
