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
#[unsafe(no_mangle)] pub extern "C-unwind" fn reg_call(
    sink:extern "C-unwind" fn(Pair)->u64, word:u64
)->u64 {sink(Pair{a:word,b:word})}
#[unsafe(no_mangle)] pub extern "C-unwind" fn stack_call(
    sink:extern "C-unwind" fn(u64,u64,u64,u64,u64,u64,u64,Pair)->u64, word:u64
)->u64 {sink(1,2,3,4,5,6,7,Pair{a:word,b:word})}
"""
DRIVER = """
#include <cstdint>
using Word = std::uint64_t;
struct alignas(32) Pair { Word a,b; };
extern "C" Word reg_call(Word (*)(Pair),Word);
extern "C" Word stack_call(Word (*)(Word,Word,Word,Word,Word,Word,Word,Pair),Word);
static Word check(Pair p) {
    if (p.a != 42 || p.b != 42) return 0;
    throw 42;
}
static Word stacked(Word,Word,Word,Word,Word,Word,Word marker,Pair p) {
    if (marker != 7) return 0;
    return check(p);
}
int main() {
    int caught = 0;
    try { reg_call(check,42); } catch (int i) { caught += i == 42; }
    try { stack_call(stacked,42); } catch (int i) { caught += i == 42; }
    return caught != 2;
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
    print("LLVM and Rustle passed both realigned C-unwind calls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
