"""Verify x86 shadow stack ELF input properties without forcing linker policy."""
import os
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


def check(file, expected=True):
    notes = run("readelf", "-n", file)
    if notes.count("SHSTK") != int(expected) or "IBT" in notes:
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

    for mode in ("branch", "full"):
        run(*cmd, "probe.rs", f"-Zcf-protection={mode}", "--emit=obj",
            fail="-Zcf-protection is not supported")
    (root / "wide.rs").write_text("""
#![feature(explicit_tail_calls)]
#![allow(incomplete_features, improper_ctypes_definitions)]
use std::arch::x86_64::__m256i;
#[unsafe(no_mangle)]
pub extern "C" fn caller(x: __m256i) -> __m256i { become callee(x) }
#[inline(never)]
pub extern "C" fn callee(x: __m256i) -> __m256i { x }
""")
    run(*cmd, "wide.rs", "-Zcf-protection=return", "--emit=obj", "--crate-type=lib",
        "-Ctarget-feature=+avx", fail="wide ABI tail transfers are incompatible with shadow stacks")

    (root / "duplicate.rs").write_text("""
core::arch::global_asm!(r#".pushsection .note.gnu.property,"a",@note
.long 4,16,5,0x00554e47,0xc0000002,4,2,0
.popsection"#);
fn main() {}
""")
    run(*cmd, "duplicate.rs", "-Zcf-protection=return", "--emit=obj",
        fail="shadow stack mode reserves .note.gnu.property")
