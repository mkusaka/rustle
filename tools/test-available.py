"""Check available_externally imports, invalid definitions and optional TLS pointers."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")


def run(*args, reject=False):
    result = subprocess.run(args, env=env, cwd=root, capture_output=True, timeout=120)
    if reject:
        if not result.returncode or b"extern_weak requires a foreign declaration" not in result.stderr:
            raise SystemExit("Missing extern_weak definition diagnostic")
        if b"internal compiler error" in result.stderr or b"panicked at" in result.stderr:
            raise SystemExit("Compiler panic while checking extern_weak")
    elif result.returncode:
        raise SystemExit(f"Linkage probe failed during {Path(args[0]).name} ({result.returncode})")
    return result.stdout.decode()


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
           "--emit=obj", "-Cpanic=abort", "-Coverflow-checks=no", "-Ccodegen-units=1"]
    (root / "imports.rs").write_text("""
#![feature(linkage, thread_local)]
#![no_std]
#[unsafe(no_mangle)]
#[linkage = "available_externally"]
#[inline(never)]
pub extern "C" fn alternate() -> u32 { 1 }
#[unsafe(no_mangle)]
#[linkage = "available_externally"]
pub static mut FALLBACK: u32 = 2;
#[unsafe(no_mangle)]
pub extern "C" fn selected() -> u32 { unsafe { alternate() + FALLBACK } }

unsafe extern "C" {
    #[thread_local]
    #[linkage = "extern_weak"]
    static OPTIONAL: *const u32;
}
#[unsafe(no_mangle)]
pub extern "C" fn slot() -> *const *const u32 { unsafe { &raw const OPTIONAL } }
""")
    run(*cmd, "imports.rs")
    table = run("readelf", "-Ws", "imports.o")
    for name in ("alternate", "FALLBACK"):
        if not re.search(rf"\bGLOBAL\s+DEFAULT\s+UND\s+{name}$", table, re.M):
            raise SystemExit(f"Expected an external definition of {name}")
    if not re.search(r"\bTLS\s+LOCAL\s+\w+\s+\d+\s+_rust_extern_with_linkage_\w+_OPTIONAL$", table, re.M):
        raise SystemExit("Missing thread-local pointer cell")
    if not re.search(r"\b(?:OBJECT|NOTYPE)\s+WEAK\s+DEFAULT\s+UND\s+OPTIONAL$", table, re.M):
        raise SystemExit("Optional symbol must be a non-TLS weak import")

    (root / "main.c").write_text("""
#include <pthread.h>
unsigned alternate(void) { return 11; }
unsigned FALLBACK = 31;
extern unsigned selected(void);
extern const unsigned *const *slot(void);
#ifdef PROVIDE
unsigned OPTIONAL = 17;
#define EXPECTED (&OPTIONAL)
#else
#define EXPECTED ((void *)0)
#endif
static void *check(void *main_slot) {
    return slot() == main_slot || *slot() != EXPECTED ? main_slot : 0;
}
int main(void) {
    pthread_t thread;
    void *result;
    if (selected() != 42 || *slot() != EXPECTED) return 1;
    if (pthread_create(&thread, 0, check, (void *)slot())) return 2;
    return pthread_join(thread, &result) || result != 0;
}
""")
    for options in ([], ["-DPROVIDE"]):
        run("gcc", "-pthread", "-fuse-ld=bfd", *options, "main.c", "imports.o", "-o", "probe")
        run("./probe")

    for item in ('pub extern "C" fn bad() {}', "pub static BAD: u32 = 3;"):
        (root / "invalid.rs").write_text("""
#![feature(linkage)]
#![no_std]
#[unsafe(no_mangle)]
#[linkage = "extern_weak"]
""" + item)
        run(*cmd, "invalid.rs", reject=True)
