"""Verify x86 CET entries and ELF input properties without forcing linker policy."""
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]


def run(*args, fail=None, source=None):
    result = subprocess.run(args, cwd=root, env=env, capture_output=True, input=source,
                            text=True, timeout=60)
    if fail is None:
        if result.returncode:
            raise SystemExit(f"Failed {Path(args[0]).name}: {result.stderr}")
    elif not result.returncode or fail not in result.stderr:
        raise SystemExit(f"Expected {fail}: {result.stderr}")
    return result.stdout


def check(file, expected=True, *, ibt=False):
    notes = run("readelf", "-n", file)
    if notes.count("SHSTK") != int(expected) or notes.count("IBT") != int(ibt):
        raise SystemExit(f"Unexpected x86 property in {Path(file).name}: {notes}")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "probe.rs").write_text("""
core::arch::global_asm!(".text", ".globl value", "value:", "mov eax, 41", "ret");
unsafe extern "C" { fn value() -> u32; }
fn main() {
    let mut x = unsafe { value() };
    unsafe { core::arch::asm!("inc {0:e}", inout(reg) x, options(nostack)); }
    assert_eq!(x, 42);
}
""")
    run(*cmd, "probe.rs", "-Zcf-protection=none", "--emit=obj", "-o", "plain.o")
    check("plain.o", False)
    run(*cmd, "probe.rs", "-Zcf-protection=return", "--emit=obj,asm,link", "-Csave-temps")
    run("./probe")
    check("probe.o")
    retained = list(root.glob("probe.*.o"))
    if len(retained) < 2:
        raise SystemExit("Expected saved codegen and assembly objects")
    for file in retained:
        check(file)
    run("as", "probe.s", "-o", "assembled.o")
    check("assembled.o")

    # GNU ld retains FEATURE_1_AND only for compatible inputs. The
    # compiler must never override this choice with a final-link flag.
    for mode in ("return", "none"):
        run("gcc", "-xc", "-c", f"-fcf-protection={mode}", "-", "-o", "helper.o",
            source="int helper(void) {return 1;}")
        run("ld.bfd", "-r", "probe.o", "helper.o", "-o", "combined.o")
        check("combined.o", mode == "return")
        run("ld.bfd", "-shared", "probe.o", "helper.o", "-o", "combined.so")
        check("combined.so", mode == "return")

    (root / "indirect.rs").write_text("""
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
static RAN: AtomicUsize = AtomicUsize::new(0);
struct Guard;
impl Drop for Guard { fn drop(&mut self) { RAN.fetch_add(1, SeqCst); } }
#[inline(never)]
fn blow() { panic!() }
#[unsafe(no_mangle)]
#[inline(never)]
pub fn guarded() { let _guard = Guard; blow(); }
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let f = std::hint::black_box(guarded as fn());
    assert!(std::panic::catch_unwind(f).is_err());
    assert_eq!(RAN.load(SeqCst), 1);
}
""")

    def entries(file):
        text = run("objdump", "-d", file)
        labels = re.findall(r"^[0-9a-f]+ <([^>]+)>:\n([^\n]+)", text, re.M)
        if not labels or any("endbr64" not in first for _, first in labels):
            raise SystemExit(f"Missing ENDBR64 in {Path(file).name}")

    for mode, level in (("branch", "0"), ("full", "3")):
        flags = [f"-Zcf-protection={mode}", "-Copt-level=" + level]
        for path in root.glob("indirect.*.o"):
            path.unlink()
        run(*cmd, *flags, "indirect.rs", "-Csave-temps", "--emit=obj,asm,link")
        run("./indirect")
        run("as", "indirect.s", "-o", "roundtrip.o")
        for path in ["indirect.o", "roundtrip.o", *root.glob("indirect.*.o")]:
            check(path, mode == "full", ibt=True)
            entries(path)
        body = run("objdump", "-d", "--disassemble=guarded", "indirect.o")
        if not re.search(r"endbr64\s*\n[^\n]*\bjmpq?\s+[0-9a-f]+ <guarded\+", body):
            raise SystemExit("Missing protected exception landing pad")

        # The x86 CLIF jump table targets are internal, unpadded blocks.
        # CET must lower switches to direct branches, even for asm labels.
        switches = Path(__file__).resolve().with_name("test-jump-tables.rs")
        run(*cmd, *flags, "-Cjump-tables=yes", switches, "--emit=obj,link")
        run("./test-jump-tables")
        entries("test-jump-tables.o")
        for name in ("switch_byte", "switch_asm"):
            body = run("objdump", "-d", f"--disassemble={name}", "test-jump-tables.o")
            if f"<{name}>:" not in body or re.search(r"\bjmpq?\s+\*", body):
                raise SystemExit(f"Unexpected indirect branch in {name}")

    # The full property is the intersection of IBT and SHSTK linker inputs.
    for mode in ("branch", "return", "full", "none"):
        run("gcc", "-xc", "-c", f"-fcf-protection={mode}", "-", "-o", "helper.o",
            source="int helper(void) {return 1;}")
        run("ld.bfd", "-r", "indirect.o", "helper.o", "-o", "combined.o")
        check("combined.o", mode in ("return", "full"), ibt=mode in ("branch", "full"))

    (root / "wide.rs").write_text("""
#![feature(explicit_tail_calls)]
#![allow(incomplete_features, improper_ctypes_definitions)]
use std::arch::x86_64::__m256i;
#[unsafe(no_mangle)]
pub extern "C" fn caller(x: __m256i) -> __m256i { become callee(x) }
#[inline(never)]
pub extern "C" fn callee(x: __m256i) -> __m256i { x }
""")
    for mode in ("return", "full"):
        run(*cmd, "wide.rs", f"-Zcf-protection={mode}", "--emit=obj", "--crate-type=lib",
            "-Ctarget-feature=+avx", fail="wide ABI tail transfers are incompatible with shadow stacks")
    run(*cmd, "wide.rs", "-Zcf-protection=branch", "--emit=obj", "--crate-type=lib",
        "-Zpatchable-function-entry=5", "-Ctarget-feature=+avx")
    entries("wide.o")

    (root / "duplicate.rs").write_text("""
core::arch::global_asm!(r#".pushsection .note.gnu.property,"a",@note
.long 4,16,5,0x00554e47,0xc0000002,4,2,0
.popsection"#);
fn main() {}
""")
    for mode in ("return", "branch", "full"):
        run(*cmd, "duplicate.rs", f"-Zcf-protection={mode}", "--emit=obj",
            fail="CF protection reserves .note.gnu.property")
