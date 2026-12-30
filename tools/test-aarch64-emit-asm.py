"""Check that AArch64 GNU assembly preserves relocations, code and data."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![no_std]
#![feature(thread_local)]
core::arch::global_asm!(r#"
    .pushsection .text.literal,"ax",%progbits
    .balign 8
    .global literal
    .type literal,%function
literal:
    ldr x0, 1f
    b 2f
1:  .quad 10
2:  ret
    .size literal, .-literal
    .popsection
"#);
unsafe extern "C" {
    fn literal() -> u64;
    fn plus(x: u64, y: u64) -> u64;
    static OFFSET: u64;
}
#[thread_local]
#[unsafe(no_mangle)]
pub static mut COUNT: u64 = 1;
#[unsafe(no_mangle)]
pub unsafe extern "C" fn invoke(x: u64) -> u64 {
    unsafe {
        let result = plus(x, literal()).wrapping_add(OFFSET).wrapping_add(COUNT);
        COUNT = COUNT.wrapping_add(1);
        result
    }
}
"""

CALLER = """
typedef unsigned long U;
const U OFFSET = 5;
extern U invoke(U);
extern __thread U COUNT;
U plus(U x, U y) { return x + y; }
int main(void) {
    return COUNT != 1 || invoke(26) != 42 || invoke(26) != 43 || COUNT != 3;
}
"""


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if "(rustle-aarch64-asm-v1)" not in report:
        raise SystemExit("Expected AArch64 GNU assembly support")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64", "-L", guest_lib]
    gcc = prefix + "gcc"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=dict(os.environ, LC_ALL="C"),
                                           text=True, timeout=180)

        (work / "entry.rs").write_text(SOURCE)
        (work / "caller.c").write_text(CALLER)
        for level, output, model in (("0", "asm,obj", "global-dynamic"), ("3", "asm", "local-exec")):
            (work / "entry.s").unlink(missing_ok=True)
            run(*rustc, "--target=" + target, "--edition=2024", "--crate-type=lib", "-Clinker=" + gcc,
                "-Ccodegen-units=1", "-Copt-level=" + level, "-Cpanic=abort", "-Cdebuginfo=2",
                "-Ztls-model=" + model, "-Zemit-stack-sizes", "--emit=" + output, "entry.rs")
            source = (work / "entry.s").read_text()
            for expected in (".inst 0x", "R_AARCH64_", ".stack_sizes", "<literal>:", ".debug_info"):
                if expected not in source:
                    raise SystemExit(f"Missing {expected} from AArch64 GNU output")
            run(prefix + "as", "entry.s", "-o", "rebuilt.o")
            literal = run(prefix + "objdump", "-d", "--disassemble=literal", "rebuilt.o")
            if "ldr" not in literal or ".word" not in literal or "ret" not in literal:
                raise SystemExit(f"Incorrect AArch64 code/data mapping: {literal}")
            for obj in (["entry.o", "rebuilt.o"] if "obj" in output else ["rebuilt.o"]):
                run(gcc, "-fuse-ld=bfd", "-pie", "-fPIE", "-Wl,-z,text,--fatal-warnings", "caller.c", obj, "-o", "probe")
                run(*runner, "./probe")
            print(f"AArch64 {output} O{level} with {model} TLS reassembled and executed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
