"""Run ELF SysV cross-object unwinding through both x86-64 target placements."""
import platform
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
CALLERS = b"""
#[repr(C, align(32))] pub struct Pair { a:u64, b:u64 }
#[unsafe(no_mangle)] pub extern "sysv64" fn explicit_read(
    _:u64,_:u64,_:u64,_:u64,_:u64,_:u64,_:u64,p:Pair
)->u64 { p.b }
#[unsafe(no_mangle)] pub extern "C" fn explicit_call(
    sink:extern "sysv64" fn(u64,u64,u64,u64,u64,u64,u64,Pair)->u64
)->u64 { sink(1,2,3,4,5,6,7,Pair{a:41,b:42}) }
unsafe extern "sysv64" {
    fn explicit_variadic(tag:u64, ...) -> u64;
}
#[unsafe(no_mangle)] pub extern "C" fn direct_variadic(v:f64) -> u64 {
    unsafe { explicit_variadic(1,2u64,3u64,4u64,5u64,6u64,7u64,v) }
}
#[unsafe(no_mangle)] pub unsafe extern "sysv64-unwind" fn unwind_variadic(
    sink:unsafe extern "sysv64-unwind" fn(u64,u64,u64,u64,u64,u64,u64,Pair,...) -> u64,
    v:f64
) -> u64 {
    unsafe { sink(1,2,3,4,5,6,7,Pair{a:41,b:42},v,99u64) }
}
#[unsafe(no_mangle)] pub extern "C-unwind" fn reg_call(
    sink:extern "C-unwind" fn(Pair)->u64, word:u64
)->u64 {sink(Pair{a:word,b:word})}
#[unsafe(no_mangle)] pub extern "C-unwind" fn stack_call(
    sink:extern "C-unwind" fn(u64,u64,u64,u64,u64,u64,u64,Pair)->u64, word:u64
)->u64 {sink(1,2,3,4,5,6,7,Pair{a:word,b:word})}
"""
DRIVER = """
#include <cstdint>
#include <cstdarg>
using Word = std::uint64_t;
struct alignas(32) Pair { Word a,b; };
extern "C" Word reg_call(Word (*)(Pair),Word);
extern "C" Word stack_call(Word (*)(Word,Word,Word,Word,Word,Word,Word,Pair),Word);
using Stacked = Word(Word,Word,Word,Word,Word,Word,Word,Pair);
extern "C" Stacked explicit_read;
extern "C" Word explicit_call(Stacked *);
static Word explicit_sink(Word,Word,Word,Word,Word,Word,Word marker,Pair p) {
    return marker == 7 && p.a == 41 && p.b == 42;
}
extern "C" Word explicit_variadic(Word tag, ...) {
    va_list ap;
    va_start(ap, tag);
    bool ok = tag == 1;
    for (Word n = 2; n <= 7; ++n) {
        Word observed = va_arg(ap, Word);
        ok &= observed == n;
    }
    double v = va_arg(ap, double);
    va_end(ap);
    return ok && v == 13.5;
}
extern "C" Word direct_variadic(double);
using Variadic = Word(Word,Word,Word,Word,Word,Word,Word,Pair,...);
extern "C" Word unwind_variadic(Variadic *,double);
static Word verify_variadic(Word,Word,Word,Word,Word,Word,Word marker,Pair p,...) {
    va_list ap;
    va_start(ap, p);
    double v = va_arg(ap, double);
    Word sentinel = va_arg(ap, Word);
    va_end(ap);
    if (marker != 7 || p.a != 41 || p.b != 42 || v != 13.5 || sentinel != 99) return 0;
    throw 42;
}
static Word check(Pair p) {
    if (p.a != 42 || p.b != 42) return 0;
    throw 42;
}
static Word stacked(Word,Word,Word,Word,Word,Word,Word marker,Pair p) {
    if (marker != 7) return 0;
    return check(p);
}
int main() {
    // The seventh integer leaves a 24-byte gap before the aligned pair.
    if (explicit_read(1,2,3,4,5,6,7,Pair{41,42}) != 42) return 2;
    if (!explicit_call(explicit_sink)) return 3;
    if (!direct_variadic(13.5)) return 4;
    int caught = 0;
    try { unwind_variadic(verify_variadic,13.5); } catch (int i) { caught += i == 42; }
    try { reg_call(check,42); } catch (int i) { caught += i == 42; }
    try { stack_call(stacked,42); } catch (int i) { caught += i == 42; }
    return caught != 3;
}
"""


def main(compiler, plugin):
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise SystemExit("requires a Linux x86-64 host")
    with tempfile.TemporaryDirectory() as cwd:
        # A libc-free FreeBSD object uses the same integer and unwind ABI
        # as the host. Exercise its real call frames with the host unwinder.
        for backend in ("llvm", plugin):
            subprocess.run([compiler, "-Zcodegen-backend="+backend, "--target",
                            "x86_64-unknown-freebsd", "--crate-type=lib", "-Cpanic=unwind",
                            "-O", "-Awarnings", "--emit=obj", "-o", "calls.o", "-"],
                           input=SOURCE+CALLERS, check=True, cwd=cwd, timeout=60)
            Path(cwd, "driver.cpp").write_text(DRIVER)
            subprocess.run(["c++", "-O2", "-Wno-psabi", "driver.cpp", "calls.o", "-o", "driver"],
                           check=True, cwd=cwd, timeout=60)
            subprocess.run(["./driver"], check=True, cwd=cwd, timeout=10)
    print("LLVM and Rustle passed aligned and variadic sysv64 calls and unwind checks")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
