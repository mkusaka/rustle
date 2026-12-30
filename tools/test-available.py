"""Check available_externally imports, invalid definitions and optional function imports."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:3])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")


runner, linker, flags = [], "gcc", []
models = ("global-dynamic", "local-dynamic", "initial-exec", "local-exec", "emulated")
if len(sys.argv) == 4 and sys.argv[3] in ("aarch64-unknown-linux-gnu", "riscv64gc-unknown-linux-gnu"):
    arch = "riscv64" if sys.argv[3].startswith("riscv64") else "aarch64"
    report = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "-vV"],
                                     env=env, text=True, timeout=120)
    if f"host: {sys.argv[3]}" not in report:
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
        linker = f"{arch}-linux-gnu-gcc"
    flags = ["--target=" + sys.argv[3], "-Clinker=" + linker]
elif len(sys.argv) != 3:
    raise SystemExit("Expected compiler and backend, optionally followed by a GNU AArch64 or RV64 target")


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
    cmd = [compiler, f"-Zcodegen-backend={backend}", *flags, "--edition=2024", "--crate-type=lib",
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
        run(linker, "-pthread", "-fuse-ld=bfd", *options, "main.c", "imports.o", "-o", "probe")
        run(*runner, "./probe")

    for item in ('pub extern "C" fn bad() {}', "pub static BAD: u32 = 3;"):
        (root / "invalid.rs").write_text("""
#![feature(linkage)]
#![no_std]
#[unsafe(no_mangle)]
#[linkage = "extern_weak"]
""" + item)
        run(*cmd, "invalid.rs", reject=True)

    # A callback and its optional TLS pointer can share the same linker
    # name. Registering the reference as data causes an incompatible
    # declaration as soon as the direct call appears in this CGU.
    (root / "callbacks.rs").write_text("""
#![feature(linkage, thread_local)]
#![no_std]
unsafe extern "C" {
    #[cfg_attr(not(ordinary), thread_local)]
    #[linkage = "extern_weak"]
    static CALLBACK: Option<unsafe extern "C" fn(u32) -> u32>;
    #[cfg(direct)]
    #[link_name = "CALLBACK"]
    fn direct_callback(n: u32) -> u32;
}
#[unsafe(no_mangle)]
pub extern "C" fn via_tls(n: u32) -> u32 {
    unsafe { match CALLBACK { Some(f) => f(n), None => 0 } }
}
#[cfg(direct)]
#[unsafe(no_mangle)]
pub extern "C" fn direct(n: u32) -> u32 { unsafe { direct_callback(n) } }
""")
    (root / "callbacks.c").write_text("""
#include <pthread.h>
extern unsigned via_tls(unsigned);
#ifdef PROVIDE
unsigned CALLBACK(unsigned n) { return n + 1; }
#define EXPECTED 42
#else
#define EXPECTED 0
#endif
#ifdef DIRECT
extern unsigned direct(unsigned);
#endif
static void *check_callback(void *p) {
    return via_tls(41) == EXPECTED ? 0 : p;
}
int main(void) {
    pthread_t t;
    void *result;
    if (via_tls(41) != EXPECTED) return 1;
#ifdef DIRECT
    if (direct(41) != EXPECTED) return 2;
#endif
    if (pthread_create(&t, 0, check_callback, &t)) return 3;
    return pthread_join(t, &result) || result != 0;
}
""")
    for model in (None, *models):
        storage = "--cfg=ordinary" if model is None else f"-Ztls-model={model}"
        for direct in (False, True):
            run(*cmd, storage, *(["--cfg=direct"] if direct else []), "callbacks.rs")
            if not direct:
                symbols = run("readelf", "-Ws", "callbacks.o")
                if not re.search(r"\b(?:FUNC|NOTYPE)\s+WEAK\s+DEFAULT\s+UND\s+CALLBACK$", symbols, re.M):
                    raise SystemExit("Missing optional function import")
            for defines in ([["-DDIRECT", "-DPROVIDE"]] if direct else [[], ["-DPROVIDE"]]):
                run(linker, "-pthread", "-fuse-ld=bfd", *defines, "callbacks.c", "callbacks.o", "-o", "callbacks")
                run(*runner, "./callbacks")
