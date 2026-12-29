"""Exercise the x86-64 libgcc control-object ABI from Rust and C."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ztls-model=emulated"]
source = """
#![no_std]
#![feature(thread_local)]
#[repr(C, align(128))]
pub struct Block(u64);
#[thread_local] #[unsafe(no_mangle)] pub static mut ALIGNED: Block = Block(5);
#[thread_local] #[unsafe(no_mangle)] pub static mut ZERO: u64 = 0;
static VALUE: u64 = 123;
#[thread_local] static REF: &'static u64 = &VALUE;
unsafe extern "C" { #[thread_local] static mut OTHER: u64; }
#[unsafe(no_mangle)]
pub extern "C" fn first() -> *mut Block { &raw mut ALIGNED }
#[unsafe(no_mangle)]
pub extern "C" fn zero() -> *mut u64 { &raw mut ZERO }
#[unsafe(no_mangle)]
pub extern "C" fn imported() -> *mut u64 { &raw mut OTHER }
#[unsafe(no_mangle)]
pub extern "C" fn value() -> u64 { *REF }
"""
caller = """
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
typedef struct {
    uintptr_t size, align, offset;
    void *template;
} control;
extern void *__emutls_get_address(control *);
extern control aligned __asm__("__emutls_v.ALIGNED");
extern control empty __asm__("__emutls_v.ZERO");
extern uint64_t *first(void), *zero(void), *imported(void), value(void);
#ifdef NATIVE
_Thread_local uint64_t OTHER = 17;
int main(void) { return imported() != &OTHER; }
#else
static uint64_t initial = 17;
control other __asm__("__emutls_v.OTHER") = {8, 8, 0, &initial};
static void check(uint64_t n) {
    assert(aligned.size == 128 && aligned.align == 128);
    assert(first() == __emutls_get_address(&aligned) && (uintptr_t)first() % 128 == 0);
    assert(zero() == __emutls_get_address(&empty));
    assert(imported() == __emutls_get_address(&other));
    assert(*first() == 5 && !*zero() && *imported() == 17 && value() == 123);
    *first() = n;
    *zero() = n+1;
    *imported() = n+2;
}
static void *worker(void *arg) { check(73); return NULL; }
int main(void) {
    pthread_t thread;
    check(42);
    assert(!pthread_create(&thread, NULL, worker, NULL));
    assert(!pthread_join(thread, NULL));
    assert(*first() == 42 && *zero() == 43 && *imported() == 44);
}
#endif
"""
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "caller.c").write_text(caller)
    options = dict(env=env, cwd=root, text=True, capture_output=True, timeout=120)

    def run(*args, source=None):
        return subprocess.run(args, **options, input=source, check=True).stdout

    flags = [*cmd, "--crate-type=lib", "-Cpanic=abort", "-Ccodegen-units=1", "-Crelocation-model=pic"]
    run(*flags, "--emit=obj=probe.o,asm=probe.s", "-", source=source)
    run("as", "--64", "--fatal-warnings", "probe.s", "-o", "roundtrip.o")
    gcc = ["gcc", "-fuse-ld=bfd", "-Wl,-z,text", "-pthread", "-pie", "caller.c"]
    for obj in ("probe.o", "roundtrip.o"):
        output = run("readelf", "-Wrs", obj)
        if re.search(r"R_X86_64_(?:TLS|DTP|TPOFF|GOTTPOFF)|\bTLS +(?:GLOBAL|LOCAL|WEAK)\b", output):
            raise SystemExit("Native TLS appeared in an emulated object")
        for symbol in ("__emutls_v.ALIGNED", "__emutls_v.ZERO", "__emutls_v.OTHER", "__emutls_get_address"):
            if symbol not in output:
                raise SystemExit("Missing emulated TLS control object or resolver")
        run(*gcc, obj, "-o", "caller")
        run("./caller")
        bad = subprocess.run([*gcc, "-DNATIVE", obj, "-o", "bad"], **options)
        if bad.returncode == 0 or "__emutls_v.OTHER" not in bad.stderr:
            raise SystemExit("A native TLS definition must not satisfy an emulated import")

    for attribute, message in (('#[unsafe(link_section = ".custom")]', "custom sections are"),
                               ('#[linkage = "weak"]', "explicit linkage is")):
        bad = subprocess.run([*flags, "--emit=obj=invalid.o", "-"], **options,
                             input=f"""#![no_std]
#![feature(thread_local, linkage)]
{attribute} #[thread_local] #[unsafe(no_mangle)] pub static mut SLOT: u64 = 1;
""")
        if bad.returncode != 1 or f"{message} unsupported for emulated TLS" not in bad.stderr:
            raise SystemExit("Expected diagnostic for unsupported emulated TLS attributes")

    # A real Rust link must resolve the helper via the normal GNU runtime.
    run(*cmd, "-Ccodegen-units=2", "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
        "-o", "app", "-", source="""
#![feature(thread_local)]
#[thread_local] static mut SLOT: u64 = 17;
#[inline(never)]
fn update(n: u64) -> u64 { unsafe { let old = SLOT; SLOT = n; old } }
fn main() {
    assert_eq!(update(41), 17);
    assert_eq!(std::thread::spawn(|| update(79)).join().unwrap(), 17);
    assert_eq!(update(3), 41);
}
""")
    run("./app")
