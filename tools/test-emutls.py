"""Exercise the x86-64, AArch64 and RV64 libgcc control-object ABI from Rust and C."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:3])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
cmd = [compiler, f"-Zcodegen-backend={backend}"]
runner, linker, assembler = [], "gcc", ["as", "--64"]
if len(sys.argv) == 4 and sys.argv[3] in ("aarch64-unknown-linux-gnu", "riscv64gc-unknown-linux-gnu"):
    arch = "riscv64" if sys.argv[3].startswith("riscv64") else "aarch64"
    marker = "(rustle-emutls-v1)" if arch == "riscv64" else "(rustle-aarch64-emutls-v1)"
    report = subprocess.check_output([*cmd, "-vV"], env=env, text=True, timeout=120)
    if marker not in report.split():
        raise SystemExit(f"Expected emulated TLS support for {arch} GNU/Linux")
    if f"host: {sys.argv[3]}" not in report:
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
        linker = f"{arch}-linux-gnu-gcc"
    assembler = [f"{arch}-linux-gnu-as" if runner else "as"]
    cmd.extend(["-Zunstable-options", "--target=" + sys.argv[3], "-Clinker=" + linker])
elif len(sys.argv) != 3:
    raise SystemExit("Expected compiler and backend, optionally followed by a GNU AArch64 or RV64 target")
cmd.extend(["--edition=2024", "-Ztls-model=emulated"])
source = """
#![no_std]
#![feature(thread_local, linkage)]
#[repr(C, align(128))]
pub struct Block(u64);
#[thread_local] #[unsafe(no_mangle)] pub static mut ALIGNED: Block = Block(5);
#[unsafe(link_section = ".rustle.zero")]
#[thread_local] #[unsafe(no_mangle)] pub static mut ZERO: u64 = 0;
#[thread_local] #[unsafe(no_mangle)] #[linkage = "weak"] pub static mut FALLBACK: u64 = 23;
unsafe extern "C" {
    #[thread_local] #[linkage = "extern_weak"] static OPTIONAL: *const u64;
}
#[unsafe(no_mangle)]
pub extern "C" fn fallback() -> *mut u64 { &raw mut FALLBACK }
#[unsafe(no_mangle)]
pub extern "C" fn optional() -> *const *const u64 { unsafe { &raw const OPTIONAL } }
#[unsafe(no_mangle)]
pub extern "C" fn optional_again() -> *const *const u64 { unsafe { &raw const OPTIONAL } }
static VALUE: u64 = 123;
#[unsafe(link_section = ".rustle.ref")]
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
extern const uint64_t *const *optional(void), *const *optional_again(void);
extern uint64_t *fallback(void);
#ifdef PROVIDE
uint64_t OPTIONAL = 19;
static uint64_t replacement = 29;
control strong __asm__("__emutls_v.FALLBACK") = {8, 8, 0, &replacement};
#define EXPECTED (&OPTIONAL)
#define DEFAULT 29
#else
#define EXPECTED NULL
#define DEFAULT 23
#endif
static uint64_t initial = 17;
control other __asm__("__emutls_v.OTHER") = {8, 8, 0, &initial};
static void check(uint64_t n) {
    assert(aligned.size == 128 && aligned.align == 128);
    assert(first() == __emutls_get_address(&aligned) && (uintptr_t)first() % 128 == 0);
    assert(zero() == __emutls_get_address(&empty));
    assert(imported() == __emutls_get_address(&other));
    assert(*first() == 5 && !*zero() && *imported() == 17 && value() == 123);
    assert(*fallback() == DEFAULT && *optional() == EXPECTED);
    assert(optional() == optional_again());
    *fallback() = n+3;
    *first() = n;
    *zero() = n+1;
    *imported() = n+2;
}
static void *worker(void *arg) {
    assert(optional() != arg);
    check(73);
    return NULL;
}
int main(void) {
    pthread_t thread;
    check(42);
    assert(!pthread_create(&thread, NULL, worker, (void *)optional()));
    assert(!pthread_join(thread, NULL));
    assert(*fallback() == 45 && *optional() == EXPECTED);
    assert(*first() == 42 && *zero() == 43 && *imported() == 44);
}
#endif
"""
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "caller.c").write_text(caller)
    options = dict(env=env, cwd=root, text=True, capture_output=True, timeout=120)

    def run(*args, source=None):
        program = "rustc" if args[0] == compiler else Path(args[0]).name
        phase = next((arg for arg in args if isinstance(arg, str)
                      and arg.startswith(("--emit=", "--crate-name=", "-Zlink-only"))), program)
        try:
            result = subprocess.run(args, **options, input=source)
        except (OSError, subprocess.TimeoutExpired):
            raise SystemExit(f"Emulated TLS {phase} invocation failed") from None
        if result.returncode:
            # Keep paths, linker arguments, symbol hashes and source private.
            stderr = result.stderr
            hints = sorted(set(re.findall(r"\berror\[(E\d{4})\]", stderr)))
            for marker in ("undefined reference", "linking with", "internal compiler error",
                           "panicked at", "multiple definition", "TLS definition", "TLS reference",
                           "cannot find", "crate type", "panic strategy", "incompatible",
                           "R_X86_64_", "R_AARCH64_", "CROSS_SLOT", "MANGLED", "WEAK_ONLY", "__emutls_v.",
                           "__emutls_get_address", "thread-local", "thread local", "thread_local"):
                if marker in stderr:
                    hints.append(marker)
            raise SystemExit(f"Emulated TLS {phase} failed ({result.returncode}): " + ", ".join(hints))
        return result.stdout

    flags = [*cmd, "--crate-type=lib", "-Cpanic=abort", "-Ccodegen-units=1", "-Crelocation-model=pic"]
    run(*flags, "--emit=obj=probe.o,asm=probe.s", "-", source=source)
    run(*assembler, "--fatal-warnings", "probe.s", "-o", "roundtrip.o")
    gcc = [linker, "-fuse-ld=bfd", "-Wl,-z,text", "-pthread", "-pie", "caller.c"]
    for obj in ("probe.o", "roundtrip.o"):
        output = run("readelf", "-Wrs", obj)
        if re.search(r"R_AARCH64_TLS|R_X86_64_(?:TLS|DTP|TPOFF|GOTTPOFF)|\bTLS +(?:GLOBAL|LOCAL|WEAK)\b", output):
            raise SystemExit("Native TLS appeared in an emulated object")
        for symbol in ("__emutls_v.ALIGNED", "__emutls_v.ZERO", "__emutls_v.OTHER", "__emutls_get_address"):
            if symbol not in output:
                raise SystemExit("Missing emulated TLS control object or resolver")
        sections = run("readelf", "-WS", obj)
        for name in ("zero", "ref"):
            if not re.search(rf"\.rustle\.{name}\s+PROGBITS\s+\S+\s+\S+\s+0*8\s", sections):
                raise SystemExit("Missing eight-byte emulated TLS template")
        if ".rela.rustle.ref" not in sections:
            raise SystemExit("Missing pointer relocation in emulated TLS template")
        if not re.search(r"\bOBJECT\s+WEAK\s+DEFAULT\s+\d+\s+__emutls_v\.FALLBACK$", output, re.M):
            raise SystemExit("Missing weak emulated TLS descriptor definition")
        if not re.search(r"\b(?:OBJECT|NOTYPE)\s+WEAK\s+DEFAULT\s+UND\s+OPTIONAL$", output, re.M):
            raise SystemExit("Expected an ordinary weak import for the optional pointer cell")
        for extra in ([], ["-DPROVIDE"]):
            run(*gcc, *extra, obj, "-o", "caller")
            run(*runner, "./caller")
        bad = subprocess.run([*gcc, "-DNATIVE", obj, "-o", "bad"], **options)
        if bad.returncode == 0 or "__emutls_v.OTHER" not in bad.stderr:
            raise SystemExit("A native TLS definition must not satisfy an emulated import")

    invalid = [(f'#[unsafe(link_section = "{name}")]', "native TLS and zero-fill sections are")
               for name in (".tdata", ".tbss.slot", ".bss", ".gnu.linkonce.td.slot")]
    invalid = [(attr, f"{msg} unsupported for emulated TLS") for attr, msg in invalid]
    invalid.append(('#[linkage = "extern_weak"]', "extern_weak requires a foreign declaration"))
    for attribute, message in invalid:
        bad = subprocess.run([*flags, "--emit=obj=invalid.o", "-"], **options,
                             input=f"""#![no_std]
#![feature(thread_local, linkage)]
{attribute} #[thread_local] #[unsafe(no_mangle)] pub static mut SLOT: u64 = 1;
""")
        if bad.returncode != 1 or message not in bad.stderr:
            raise SystemExit("Expected diagnostic for unsupported emulated TLS attributes")

    # A real Rust link must resolve the helper via the normal GNU runtime.
    run(*cmd, "-Ccodegen-units=2", "-Clinker=" + linker, "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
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
    run(*runner, "./app")

    # Access public statics directly from a second Rust crate. A function
    # call into the defining rlib alone would never test the import ABI.
    rlib = [*cmd, "--crate-type=rlib", "-Cpanic=abort", "-Ccodegen-units=1", "-Crelocation-model=pic"]
    run(*rlib, "--crate-name=slots", "-o", "libslots.rlib", "-", source="""
#![no_std]
#![feature(thread_local, linkage)]
#[thread_local] #[unsafe(export_name = "CROSS_SLOT")] #[linkage = "weak_odr"]
#[unsafe(link_section = ".rustle.cross")]
pub static mut SLOT: u64 = 31;
#[thread_local] pub static mut MANGLED: u64 = 37;
// No accessor: this dependency symbol must survive in symbols.o by itself.
#[thread_local] #[used] #[unsafe(no_mangle)] pub static mut RETAIN_ONLY: u64 = 53;
#[inline(never)]
pub fn addresses() -> (*mut u64, *mut u64) {
    (&raw mut SLOT, &raw mut MANGLED)
}
""")
    # A weak descriptor as the only symbol needed from its archive must
    # still cause the linker to extract the defining object.
    run(*rlib, "--crate-name=weakslot", "-o", "libweakslot.rlib", "-", source="""
#![no_std]
#![feature(thread_local, linkage)]
#[thread_local] #[linkage = "weak"] #[unsafe(no_mangle)]
pub static mut WEAK_ONLY: u64 = 43;
""")
    for name in ("slots", "weakslot"):
        archive = root / f"lib{name}.rlib"
        if not archive.is_file() or archive.read_bytes()[:8] != b"!<arch>\n":
            raise SystemExit(f"Missing emulated TLS {name} rlib")
    # A native GNU consumer can also use the Rust rlibs without rustc's
    # symbols.o or a standard library. Require BFD to extract the weak-only
    # archive member and verify TLS after loading an ordinary shared object.
    run(*flags, "--crate-name=direct", "--extern=slots=libslots.rlib",
        "--extern=weakslot=libweakslot.rlib", "-Cdebug-assertions=no",
        "--emit=obj=direct.o,asm=direct.s", "-", source="""
#![no_std]
#![feature(thread_local)]
#[unsafe(no_mangle)]
pub extern "C" fn replace_slots(old: u64, new: u64) -> u32 {
    let slot = &raw mut slots::SLOT;
    let mangled = &raw mut slots::MANGLED;
    let weak = &raw mut weakslot::WEAK_ONLY;
    let pair = slots::addresses();
    if slot != pair.0 || mangled != pair.1 { return 1; }
    unsafe {
        if old == 0 {
            if *slot != 31 || *mangled != 37 || *weak != 43 { return 2; }
        } else if *slot != old || *mangled != old || *weak != old { return 3; }
        *slot = new;
        *mangled = new;
        *weak = new;
    }
    0
}
""")
    (root / "direct.c").write_text("""
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
extern uint32_t replace_slots(uint64_t, uint64_t);
static void *worker(void *arg) {
    assert(!replace_slots(0, 79));
    assert(!replace_slots(79, 83));
    return NULL;
}
int main(void) {
    pthread_t t;
    assert(!replace_slots(0, 41));
    assert(!pthread_create(&t, NULL, worker, NULL));
    assert(!pthread_join(t, NULL));
    assert(!replace_slots(41, 42));
}
""")
    run(*assembler, "--fatal-warnings", "direct.s", "-o", "direct-roundtrip.o")
    for obj in ("direct.o", "direct-roundtrip.o"):
        table = run("readelf", "-Wrs", obj)
        if re.search(r"R_AARCH64_TLS|R_X86_64_(?:TLS|DTP|TPOFF|GOTTPOFF)|\bTLS\s+(?:GLOBAL|LOCAL|WEAK)\b", table):
            raise SystemExit("Native TLS escaped into an emulated Rust import")
        run(linker, "-fuse-ld=bfd", "-shared", "-Wl,-z,defs,-z,text", obj,
            "libslots.rlib", "libweakslot.rlib", "-o", "libdirect.so")
        run(linker, "-fuse-ld=bfd", "-pthread", "direct.c", "-L.", "-ldirect",
            "-Wl,-rpath,$ORIGIN", "-o", "direct")
        run(*runner, "./direct")

    consumer = """
#![feature(thread_local)]
fn check(n: u64) {
    let weak = unsafe { &raw mut weakslot::WEAK_ONLY };
    unsafe {
        assert_eq!(*weak, 43);
        *weak = n;
    }
    let pair = unsafe { (&raw mut slots::SLOT, &raw mut slots::MANGLED) };
    assert_eq!(pair, slots::addresses());
    unsafe {
        assert_eq!((*pair.0, *pair.1), (31, 37));
        *pair.0 = n;
        *pair.1 = n + 1;
    }
}
fn main() {
    check(41);
    std::thread::spawn(|| check(79)).join().unwrap();
    let final_value = unsafe { weakslot::WEAK_ONLY };
    assert_eq!(final_value, 41);
    let pair = slots::addresses();
    unsafe { assert_eq!((*pair.0, *pair.1), (41, 42)); }
}
"""
    link = ["--extern=slots=libslots.rlib", "--extern=weakslot=libweakslot.rlib",
            "-Cpanic=abort", "-Ccodegen-units=1", "-Clinker=" + linker,
            "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
    run(*cmd, *link, "--crate-name=consumer_obj", "--emit=obj=consumer.o", "-", source=consumer)
    names = run("readelf", "-Ws", "consumer.o")
    for symbol in (r"__emutls_v\.CROSS_SLOT", r"__emutls_v\.WEAK_ONLY", r"__emutls_v\.\S*MANGLED\S*"):
        if not re.search(rf"\bGLOBAL\s+\w+\s+UND\s+{symbol}$", names, re.M):
            raise SystemExit("Missing Rust cross-crate emulated TLS import")
    run(*cmd, *link, "--crate-name=consumer", "--emit=link=consumer", "-", source=consumer)
    run(*runner, "./consumer")

    # The driver writes unadjusted CrateInfo to .rlink, then reads it in a
    # fresh session. The second compiler can omit the original TLS option.
    # Check the synthetic undefined reference itself: dropping it entirely
    # would also avoid BFD's TLS mismatch but defeat archive extraction.
    for name, repeat in (("implicit", False), ("explicit", True)):
        out = root / name
        out.mkdir()
        run(*cmd, *link, "--crate-name=delayed", "--out-dir", out, "-Zno-link", "-", source=consumer)
        saved = out / "delayed.rlink"
        binary = out / "delayed"
        if not saved.is_file() or binary.exists():
            raise SystemExit("Expected separate emulated TLS compilation")
        selector = cmd if repeat else cmd[:-1]
        run(*selector, "-Cpanic=abort", "-Clinker=" + linker, "-Clinker-features=-lld",
            "-Clink-arg=-fuse-ld=bfd", "-Csave-temps", "-Zlink-only", saved)
        objects = list(out.glob("rustc*/symbols.o"))
        if len(objects) != 1:
            raise SystemExit("Missing retained linker symbol object")
        symbols = run("readelf", "-Ws", objects[0])
        if not re.search(r"\b(?:OBJECT|NOTYPE)\s+GLOBAL\s+\w+\s+UND\s+__emutls_v\.RETAIN_ONLY$",
                         symbols, re.M):
            raise SystemExit("Missing retained ordinary emutls reference in symbols.o")
        if re.search(r"\bTLS\s+\w+\s+\w+\s+UND\s+__emutls_v\.", symbols):
            raise SystemExit("Native TLS type on emulated descriptor in symbols.o")
        run(*runner, binary)

    # A native user symbol can have exactly the same spelling as the
    # preceding descriptor. -Zlink-only must not guess from the prefix.
    native = [*cmd[:-1], "-Ztls-model=global-dynamic"]
    run(*native, "--crate-type=rlib", "-Cpanic=abort", "--crate-name=ordinary",
        "-o", "libordinary.rlib", "-", source="""
#![no_std]
#![feature(thread_local)]
#[thread_local] #[used] #[unsafe(export_name = "__emutls_v.RETAIN_ONLY")]
pub static mut SLOT: u64 = 67;
""")
    out = root / "native"
    out.mkdir()
    run(*native, "--extern=ordinary=libordinary.rlib", "-Cpanic=abort", "--crate-name=native_tls",
        "--out-dir", out, "-Zno-link", "-", source="""
#![feature(thread_local)]
fn main() {
    let value = unsafe { ordinary::SLOT };
    assert_eq!(value, 67);
}
""")
    run(*cmd[:-1], "-Cpanic=abort", "-Clinker=" + linker, "-Clinker-features=-lld",
        "-Clink-arg=-fuse-ld=bfd", "-Csave-temps", "-Zlink-only", out / "native_tls.rlink")
    objects = list(out.glob("rustc*/symbols.o"))
    if len(objects) != 1 or not re.search(
            r"\bTLS\s+GLOBAL\s+\w+\s+UND\s+__emutls_v\.RETAIN_ONLY$",
            run("readelf", "-Ws", objects[0]), re.M):
        raise SystemExit("Lost native TLS type on descriptor-shaped export")
    run(*runner, out / "native_tls")

    mismatch = subprocess.run([*cmd[:-1], "-Ztls-model=global-dynamic", *link, "-o", "mixed", "-"],
                              input=consumer, **options)
    if not mismatch.returncode or "CROSS_SLOT" not in mismatch.stderr:
        raise SystemExit("A native Rust consumer must not link to an emulated TLS descriptor")
